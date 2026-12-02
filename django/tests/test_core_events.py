"""이벤트 구독 멱등(M0.2 ⑤, spec/modules/core.md 「구독」) — 저장·발행·배달·수신 기한."""

import io
import json
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction

from sandcorp_kit.core import events, outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.events import EventEnvelope, emit, event_key, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.models import Outbox, ProcessedEvent, Tenant

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "spec" / "vectors" / "core" / "event-key.json"
NAME = "sheets.import.committed"
START = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)


@dataclass
class Calls:
    seen: list[tuple[str, str, str | None]] = field(default_factory=list)
    fail: list[Exception] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def handler(self, group: str) -> events.Handler:
        def receive(envelope: EventEnvelope) -> None:
            with self.lock:
                self.seen.append((group, envelope.event_id, envelope.tenant_id))
            if self.fail:
                raise self.fail.pop(0)

        return receive


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[Calls]:
    """이 시험의 구독자만 둔다(데모 구독자를 뺀다)."""
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))
    found = Calls()
    subscriber(NAME, group="t.first")(found.handler("t.first"))
    yield found


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def hanbit(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def dasan(db: None) -> Tenant:
    return Tenant.objects.create(slug="dasan", name="다산")


def _rows() -> list[Outbox]:
    return list(Outbox.objects.filter(topic=events.TOPIC).order_by("created_at", "idempotency_key"))


# --- ⓐ 저장: event_key ---


def test_event_key_vectors() -> None:
    cases = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    assert len(cases) >= 6
    for case in cases:
        args = case["input"]
        got = event_key(args["tenant"], args["source"], args["name"], args["group"], args["id"])
        assert got == case["key"], case["why"]
        assert re.fullmatch(r"[0-9a-f]{64}", got)


def test_event_key_fields_do_not_collide() -> None:
    base = ("t1", "kit", NAME, "g.a", "e1")
    keys = {
        event_key(*base),
        event_key(None, *base[1:]),
        event_key("t2", *base[1:]),
        event_key("t1", "pg:acct", *base[2:]),
        event_key("t1", "kit", "ai.run.completed", "g.a", "e1"),
        event_key("t1", "kit", NAME, "g.b", "e1"),
        event_key("t1", "kit", NAME, "g.a", "e2"),
        event_key("t1", "a|b", "c", "g.a", "e1"),
        event_key("t1", "a", "b|c", "g.a", "e1"),
        event_key("t1", "a%7Cb", "c", "g.a", "e1"),
    }
    assert len(keys) == 10


@pytest.mark.django_db
def test_processed_event_unique_constraint_is_recognised() -> None:
    values = {
        "event_key": "k" * 64,
        "source": "kit",
        "name": NAME,
        "group": "g.a",
        "event_id": "e1",
        "processed_at": START,
    }
    ProcessedEvent.objects.create(**values)
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        ProcessedEvent.objects.create(**values)
    assert is_violation(caught.value, ProcessedEvent, events.UNIQUE_KEY)


# --- ⓑ 발행 ---


def test_kit_events_match_spec_events_md() -> None:
    """본문 표와 「호환」 표가 각각 키트 사건 11개를 한 번씩, 사건마다 호환 벡터가 있다."""
    text = (ROOT / "spec" / "events.md").read_text(encoding="utf-8")
    body, compat = text.split("## 호환", 1)
    for part in (body, compat):
        names = re.findall(r"^\| `([a-z_.]+)` \|", part, flags=re.MULTILINE)
        assert sorted(names) == sorted(events.KIT_EVENTS)
    for name in events.KIT_EVENTS:
        assert (ROOT / "spec" / "vectors" / "core" / "events" / f"{name}.json").is_file(), name


def test_declaration_errors(calls: Calls) -> None:
    with pytest.raises(KitConfigError):
        subscriber("no.such.event", group="t.x")
    with pytest.raises(KitConfigError):
        subscriber(NAME, group="NoGroup")
    with pytest.raises(KitConfigError):
        subscriber(NAME, group="t.first")(lambda envelope: None)  # (event, group) 겹침
    with pytest.raises(KitConfigError):
        emit("no.such.event", payload={})
    with pytest.raises(KitConfigError):
        events.declare_event("perm.role.changed")
    with pytest.raises(KitConfigError):
        emit(NAME, payload={}, source="pg:acct")  # 바깥 사건은 event_id 가 필요


def test_emit_fans_out_one_row_per_group_in_the_business_transaction(
    calls: Calls, hanbit: Tenant
) -> None:
    subscriber(NAME, group="t.second")(calls.handler("t.second"))
    with with_tenant(hanbit):
        envelope = emit(NAME, aggregate=hanbit, payload={"job": 1})
    rows = _rows()
    assert [r.payload["group"] for r in rows] == ["t.first", "t.second"]
    assert {r.tenant_id for r in rows} == {hanbit.pk}
    assert rows[0].idempotency_key == envelope.key("t.first")
    assert envelope.aggregate == f"kit_core.Tenant:{hanbit.pk}"
    assert envelope.received_at == envelope.occurred_at
    assert envelope.deadline_basis == "occurred_at"

    with pytest.raises(RuntimeError), transaction.atomic(), with_tenant(hanbit):
        emit(NAME, payload={"job": 2})
        raise RuntimeError("업무 롤백")
    assert len(_rows()) == 2


@pytest.mark.django_db
def test_no_subscriber_no_row_and_global_event_has_null_tenant(
    calls: Calls, hanbit: Tenant
) -> None:
    emit("jobs.run.failed", payload={"run": 1})
    assert _rows() == []
    with with_tenant(hanbit):
        envelope = emit(NAME, payload={"job": 1}, tenant=None)
    assert envelope.tenant_id is None
    assert [r.tenant_id for r in _rows()] == [None]


def test_emit_sends_sync_signal_with_same_kwargs(calls: Calls, hanbit: Tenant) -> None:
    from django.dispatch import Signal

    signal = Signal()
    got: list[dict[str, object]] = []

    def receiver(sender: object, **kwargs: object) -> None:
        got.append({"sender": sender, **kwargs})

    signal.connect(receiver)
    with with_tenant(hanbit):
        emit(NAME, payload={"job": 1}, signal=signal, sender=Tenant, signal_kwargs={"job": hanbit})
    got[0].pop("signal")
    assert got == [{"sender": Tenant, "job": hanbit}]


# --- ⓒ 배달 ---


def test_first_delivery_calls_subscriber_once_and_records(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    with with_tenant(hanbit):
        envelope = emit(NAME, payload={"job": 1})
    worker.run_once("w1")
    assert calls.seen == [("t.first", envelope.event_id, hanbit.pk)]
    processed = ProcessedEvent.objects.get()
    assert (processed.event_key, processed.tenant_id, processed.group) == (
        envelope.key("t.first"),
        hanbit.pk,
        "t.first",
    )
    assert _rows()[0].status == "done"


def test_lease_expired_redelivery_does_not_call_again(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    with with_tenant(hanbit):
        emit(NAME, payload={"job": 1})
    row = _rows()[0]
    handler = outbox.handler_for(events.TOPIC)
    assert handler is not None
    assert handler.lookup(row) is outbox.Seen.NOT_FOUND
    with with_tenant(hanbit):
        handler.send(row)  # 처리 표 커밋 뒤 Outbox finish 를 잃었다
    assert handler.lookup(row) is outbox.Seen.DONE
    worker.run_once("w1")  # 같은 행을 다시 집어도
    assert len(calls.seen) == 1
    assert ProcessedEvent.objects.count() == 1
    assert _rows()[0].status == "done"


def test_same_external_event_again_is_zero_and_other_tenant_or_source_is_each_once(
    calls: Calls, hanbit: Tenant, dasan: Tenant, clock: FixedClock
) -> None:
    for tenant, source in [(hanbit, "pg:acct1"), (hanbit, "pg:acct1"), (dasan, "pg:acct1")]:
        with with_tenant(tenant):
            emit(NAME, payload={}, source=source, event_id="pay_123")
    with with_tenant(hanbit):
        emit(NAME, payload={}, source="pg:acct2", event_id="pay_123")
    worker.run_once("w1")
    assert sorted(calls.seen) == sorted(
        [("t.first", "pay_123", hanbit.pk)] * 2 + [("t.first", "pay_123", dasan.pk)]
    )
    assert ProcessedEvent.objects.count() == 3


def test_same_external_event_in_a_new_outbox_row_is_zero(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    """웹훅 재전송이 (옛 행을 지운 뒤) 새 Outbox 행을 만들어도 멱등 키가 같아 구독자 0번."""
    with with_tenant(hanbit):
        emit(NAME, payload={}, source="pg:acct1", event_id="pay_9")
    worker.run_once("w1")
    Outbox.objects.filter(topic=events.TOPIC).delete()
    with with_tenant(hanbit):
        emit(NAME, payload={}, source="pg:acct1", event_id="pay_9")
    worker.run_once("w1")
    assert len(calls.seen) == 1
    assert _rows()[0].status == "done"


def test_subscriber_exception_rolls_back_record_and_retry_calls_once(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    calls.fail.append(RuntimeError("구독자 실패"))
    with with_tenant(hanbit):
        emit(NAME, payload={})
    worker.run_once("w1")
    assert ProcessedEvent.objects.count() == 0
    assert _rows()[0].status == "pending"
    clock.advance(3600)
    worker.run_once("w1")
    assert len(calls.seen) == 2  # 실패 1 + 재시도 1
    assert ProcessedEvent.objects.count() == 1


def test_other_integrity_error_in_subscriber_is_not_swallowed(
    hanbit: Tenant, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))

    @subscriber(NAME, group="t.dup")
    def duplicate(envelope: EventEnvelope) -> None:
        Tenant.objects.create(slug="hanbit", name="겹침")  # 다른 유일 제약

    with with_tenant(hanbit):
        emit(NAME, payload={})
    worker.run_once("w1")
    row = _rows()[0]
    assert row.status != "done"
    assert "IntegrityError" in row.last_error
    assert ProcessedEvent.objects.count() == 0


# --- 수신 기한 ---


def test_kit_event_deadline_uses_occurred_at_with_400_day_boundary(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    with with_tenant(hanbit):
        emit(NAME, payload={})
        emit(NAME, payload={})
    first, second = _rows()
    clock.advance(timedelta(days=400).total_seconds())
    handler = outbox.handler_for(events.TOPIC)
    assert handler is not None
    with with_tenant(hanbit):
        handler.send(first)  # 정각 — 받는다
    clock.advance(1)
    with with_tenant(hanbit), pytest.raises(events.EventTooOld):
        handler.send(second)
    assert len(calls.seen) == 1


def test_external_without_stable_occurred_at_uses_received_at(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    old = START - timedelta(days=900)
    with with_tenant(hanbit):
        envelope = emit(NAME, payload={}, source="pg:a", event_id="x1", occurred_at=old)
        assert (envelope.deadline_basis, envelope.received_at) == ("received_at", START)
        with pytest.raises(events.EventTooOld):
            emit(
                NAME,
                payload={},
                source="pg:a",
                event_id="x2",
                occurred_at=old,
                stable_occurred_at=True,
            )
    worker.run_once("w1")
    assert len(calls.seen) == 1


def test_retry_keeps_received_at_and_too_old_delivery_is_dead(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    calls.fail.append(RuntimeError("일시"))
    with with_tenant(hanbit):
        envelope = emit(NAME, payload={}, source="pg:a", event_id="x1")
    worker.run_once("w1")
    stored = EventEnvelope.from_json(_rows()[0].payload["envelope"])
    assert stored.received_at == envelope.received_at
    clock.advance(timedelta(days=401).total_seconds())
    worker.run_once("w1")
    row = _rows()[0]
    assert row.status == "dead"
    assert "event_too_old" in row.last_error or "수신 기한" in row.last_error
    assert len(calls.seen) == 1


@pytest.mark.parametrize("command", ["kit_outbox", "kit_events"])
def test_kit_outbox_requeue_of_too_old_event_is_refused_and_unchanged(
    calls: Calls, hanbit: Tenant, clock: FixedClock, command: str
) -> None:
    """두 CLI 가 같은 길(`outbox.requeue`)·같은 훅 — 같은 결과."""
    with with_tenant(hanbit):
        emit(NAME, payload={})
    clock.advance(timedelta(days=401).total_seconds())
    worker.run_once("w1")
    row = _rows()[0]
    assert row.status == "dead"
    before = (row.status, row.attempts, row.max_attempts)
    with pytest.raises(CommandError, match="event_too_old"):
        call_command(command, "requeue", row.pk)
    row.refresh_from_db()
    assert (row.status, row.attempts, row.max_attempts) == before


@pytest.mark.parametrize("command", [None, "kit_outbox", "kit_events"])
def test_requeued_processed_event_calls_zero(
    calls: Calls, hanbit: Tenant, clock: FixedClock, command: str | None
) -> None:
    with with_tenant(hanbit):
        emit(NAME, payload={})
    row = _rows()[0]
    handler = outbox.handler_for(events.TOPIC)
    assert handler is not None
    with with_tenant(hanbit):
        handler.send(row)
    Outbox.objects.filter(pk=row.pk).update(status="dead")
    if command is None:
        outbox.requeue(row.pk, actor="test")
    else:
        call_command(command, "requeue", row.pk, stdout=io.StringIO())
    worker.run_once("w1")
    assert len(calls.seen) == 1
    assert _rows()[0].status == "done"


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 시험은 PostgreSQL·MySQL")
def test_concurrent_delivery_of_same_key_records_one(calls: Calls) -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        emit(NAME, payload={})
    row = _rows()[0]
    handler = outbox.handler_for(events.TOPIC)
    assert handler is not None
    errors: list[BaseException] = []
    start = threading.Barrier(2)

    def deliver() -> None:
        from django.db import connection as own

        try:
            start.wait()
            with with_tenant(tenant):
                handler.send(row)
        except BaseException as error:  # 시험이 모은다
            errors.append(error)
        finally:
            own.close()

    threads = [threading.Thread(target=deliver) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=8)
    assert errors == []
    assert len(calls.seen) == 1
    assert ProcessedEvent.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_processed_events_migration_rollback_then_forward() -> None:
    """`0004_processed_events` 되돌림 — 표가 없어졌다 돌아온다. 앞으로 가는 실제 `migrate` 의
    사전 점검(E141 포함)이 막지 않는다."""
    from django.db.migrations.executor import MigrationExecutor

    table = ProcessedEvent._meta.db_table
    # `migrate()` 로 되돌리면 프로젝트 전체 마이그레이션의 상태를 모델로 다 그려(렌더) CPU 가 1초
    # 넘게 든다. 되돌릴 계획은 그대로 받고, 마이그레이션마다 그것의 조상만으로 만든 직전 상태에서
    # 되돌린다(`sqlmigrate --backwards` 와 같은 방식).
    executor = MigrationExecutor(connection)
    plan = executor.migration_plan([("kit_core", "0003_ops_settings")])
    assert ("kit_core", "0004_processed_events") in {(m.app_label, m.name) for m, _ in plan}
    # 되돌리는 것은 kit_core 뿐 아니라 그것에 기대는 앱(kit_notify 0005~)도 있다 — 끝에 전부
    # 원래 끝점으로 되돌려 뒤 시험의 DB 를 어질러 두지 않는다.
    for migration, backwards in plan:
        assert backwards
        before = executor.loader.project_state((migration.app_label, migration.name), at_end=False)
        executor.unapply_migration(before, migration)
    try:
        assert table not in connection.introspection.table_names()
    finally:
        call_command("migrate", verbosity=0, skip_checks=False)  # 되돌린 앱 전부 — 각자 끝점으로
    assert table in connection.introspection.table_names()
    applied = MigrationExecutor(connection).loader.applied_migrations
    missing = [(m.app_label, m.name) for m, _ in plan if (m.app_label, m.name) not in applied]
    assert missing == []  # 되돌렸던 앱의 마이그레이션이 하나도 빠지지 않고 적용돼 있다
    values = {
        "source": "kit",
        "name": NAME,
        "group": "g.a",
        "event_id": "e1",
        "processed_at": START,
    }
    ProcessedEvent.objects.create(event_key="r" * 64, **values)
    with pytest.raises(IntegrityError), transaction.atomic():
        ProcessedEvent.objects.create(event_key="r" * 64, **values)


def test_kit_events_dead_lists_dead_event_rows_only(
    calls: Calls, hanbit: Tenant, clock: FixedClock
) -> None:
    with with_tenant(hanbit):
        emit(NAME, payload={})
    clock.advance(timedelta(days=401).total_seconds())
    worker.run_once("w1")
    other = outbox.enqueue("demo.import_summary", {}, idempotency_key="other", tenant=None)
    Outbox.objects.filter(pk=other.pk).update(status="dead")
    out = io.StringIO()
    call_command("kit_events", "dead", stdout=out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(f"{_rows()[0].pk} {NAME} t.first tenant={hanbit.pk} ")


def test_kit_events_requeue_refuses_non_event_row_and_missing_id(db: None) -> None:
    other = outbox.enqueue("demo.import_summary", {}, idempotency_key="other", tenant=None)
    Outbox.objects.filter(pk=other.pk).update(status="dead")
    with pytest.raises(CommandError, match="not_found"):
        call_command("kit_events", "requeue", other.pk)
    with pytest.raises(CommandError, match="not_found"):
        call_command("kit_events", "requeue", "01NOPE")
    other.refresh_from_db()
    assert other.status == "dead"


def _test_module_handler(envelope: EventEnvelope) -> None:
    return None


@pytest.mark.parametrize("testing", [True, False])
def test_test_module_subscriber_only_while_testing(testing: bool) -> None:
    """시험 모듈(`tests`·`test_*`)의 구독자는 `TESTING` 일 때만 — 운영은 subscribers.py 만."""
    from django.conf import settings
    from django.test import override_settings

    key = ("sheets.import.committed", "demo.test_module")
    found = events.Subscriber(*key, _test_module_handler)
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "TESTING": testing}):
        if testing:
            events.SUBSCRIBERS.validate(key, found)
        else:
            with pytest.raises(KitConfigError, match=r"subscribers\.py"):
                events.SUBSCRIBERS.validate(key, found)
