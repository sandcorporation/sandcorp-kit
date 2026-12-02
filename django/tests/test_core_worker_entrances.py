"""오류 규칙의 워커 입구 — Outbox·`JobRun`(spec/modules/core.md 「워커 결과」·입구 표).

행 결과 자체는 호환 벡터(`core/compat/errors/worker.json`·`notify-message/`)가 고정한다. 여기서는
입구마다 성공·거부와 곁가지(운영 알림·보안 기록·콜백 예외·재시도 0)를 본다.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    Conflict,
    KitConfigError,
    NeedsHuman,
    NotPermitted,
    Rejected,
    Transient,
)
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.jobs.registry import JobContext

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.worker-entrance"


@dataclass
class _Handler:
    raises: list[BaseException] = field(default_factory=list)
    failed_raises: BaseException | None = None
    sends: int = 0
    failed_calls: list[str] = field(default_factory=list)

    def send(self, row: Outbox) -> None:
        self.sends += 1
        if self.raises:
            raise self.raises.pop(0)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        self.failed_calls.append(f"{row.status}:{error}")
        if self.failed_raises is not None:
            raise self.failed_raises


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False)
    yield seen
    kit_ops_alert.disconnect(receiver)


@pytest.fixture
def tenant(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _outbox(
    tenant: Tenant,
    handler: _Handler,
    clock: FixedClock,
    picks: int = 1,
    *,
    extra_steps: bool = True,
) -> Outbox:
    """`picks` 바퀴 돌린다. `extra_steps=False` 면 바퀴마다 얹히는 다른 단계(정기 작업 등)를 빼고
    Outbox 만 돈다 — 시계가 하루씩 가면 그 단계마다 모든 정기 작업이 새로 돌아 시험 비용이 된다."""
    for_this_test(outbox.HANDLERS.override({TOPIC: handler}))
    with with_tenant(tenant):
        row = outbox.enqueue(TOPIC, {"n": 1}, idempotency_key="k1")
    steps = worker._extra_steps if extra_steps else []
    with patch.object(worker, "_extra_steps", steps):
        for _ in range(picks):
            worker.run_once("w1")
            clock.advance(24 * 3600)
    row.refresh_from_db()
    return row


def _denied() -> list[tuple[str, str, object]]:
    return [
        (e.action, e.meta["reason"], e.meta["source"])
        for e in AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY)
    ]


# --- Outbox ---


def test_outbox_success_done_without_side_effects(
    tenant: Tenant, clock: FixedClock, alerts: list[str]
) -> None:
    handler = _Handler()
    row = _outbox(tenant, handler, clock)
    assert (row.status, handler.sends, handler.failed_calls, alerts) == ("done", 1, [], [])


def test_outbox_same_conflict_is_dead_without_retry(
    tenant: Tenant, clock: FixedClock, alerts: list[str]
) -> None:
    handler = _Handler(raises=[Conflict("같은 결과"), Conflict("같은 결과")])
    row = _outbox(tenant, handler, clock, picks=3)
    assert (row.status, row.attempts, handler.sends) == ("dead", 1, 1)
    assert handler.failed_calls == ["dead:Conflict: 같은 결과"]
    assert alerts == [] and _denied() == []


def test_outbox_not_permitted_is_dead_with_security_record(
    tenant: Tenant, clock: FixedClock
) -> None:
    handler = _Handler(raises=[NotPermitted("권한 없음")])
    row = _outbox(tenant, handler, clock)
    assert (row.status, handler.failed_calls) == ("dead", ["dead:NotPermitted: 권한 없음"])
    assert _denied() == [("worker.denied", "forbidden", f"outbox:{TOPIC}")]


def test_outbox_needs_human_is_unknown_with_alert(
    tenant: Tenant, clock: FixedClock, alerts: list[str]
) -> None:
    handler = _Handler(raises=[NeedsHuman("응답 없음")])
    row = _outbox(tenant, handler, clock, picks=2)
    assert (row.status, handler.sends, handler.failed_calls) == (
        "unknown",
        1,
        ["unknown:응답 없음"],
    )
    assert alerts == [f"worker outbox:{TOPIC}"]


@pytest.mark.parametrize("error", [KitConfigError("키 없음"), ImproperlyConfigured("키 없음")])
def test_outbox_config_error_is_dead_with_alert(
    tenant: Tenant,
    clock: FixedClock,
    alerts: list[str],
    error: ImproperlyConfigured,
) -> None:
    handler = _Handler(raises=[error])
    row = _outbox(tenant, handler, clock, picks=2)
    assert (row.status, handler.sends) == ("dead", 1)
    assert handler.failed_calls == [f"dead:{type(error).__name__}: 키 없음"]
    assert alerts == [f"worker outbox:{TOPIC}"]


def test_outbox_transient_retries_then_alerts_when_exhausted(
    tenant: Tenant, clock: FixedClock, alerts: list[str]
) -> None:
    handler = _Handler(raises=[Transient(f"끊김 {i}") for i in range(outbox.MAX_ATTEMPTS)])
    row = _outbox(tenant, handler, clock, picks=outbox.MAX_ATTEMPTS + 1)
    assert (row.status, row.attempts, handler.sends) == (
        "dead",
        outbox.MAX_ATTEMPTS,
        outbox.MAX_ATTEMPTS,
    )
    assert handler.failed_calls == ["dead:끊김 7"]
    assert alerts == [f"worker outbox:{TOPIC}"]


def test_outbox_failed_callback_exception_keeps_state_and_logs(
    tenant: Tenant, clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    handler = _Handler(raises=[Rejected("번호 오류")], failed_raises=RuntimeError("콜백 버그"))
    with caplog.at_level(logging.ERROR, logger="sandcorp_kit.ops"):
        row = _outbox(tenant, handler, clock, picks=2)
    assert (row.status, row.attempts, handler.sends) == ("dead", 1, 1)
    assert handler.failed_calls == ["dead:번호 오류"]
    assert any("failed 콜백 예외" in r.getMessage() for r in caplog.records)


# --- JobRun ---


def _job(monkeypatch: pytest.MonkeyPatch, raises: BaseException | None) -> tuple[JobRun, int]:
    for_this_test(registry.JOBS.override({}, clear=True))
    calls: list[str] = []

    def body(run: JobContext) -> str:
        calls.append(run.key)
        if raises is not None:
            raise raises
        return "ok"

    registry.periodic("t.entrance", cron="0 * * * *", tz="UTC", scope="global", retries=2)(body)
    run = runner.run_now("t.entrance", "w1")
    return JobRun.objects.get(pk=run.pk), len(calls)


@pytest.mark.django_db
def test_jobrun_success_ok(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, alerts: list[str]
) -> None:
    run, calls = _job(monkeypatch, None)
    assert (run.status, run.error, calls, alerts) == ("ok", "", 1, [])


@pytest.mark.django_db
def test_jobrun_transient_retries_within_retries(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, alerts: list[str]
) -> None:
    run, _ = _job(monkeypatch, Transient("잠시"))
    assert (run.status, run.error, alerts) == ("pending", "Transient: 잠시", [])


@pytest.mark.django_db
def test_jobrun_conflict_fails_without_retry(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, alerts: list[str]
) -> None:
    run, calls = _job(monkeypatch, Conflict("같은 결과"))
    assert (run.status, run.error, calls, alerts) == ("failed", "Conflict: 같은 결과", 1, [])


@pytest.mark.django_db
def test_jobrun_not_permitted_fails_with_security_record(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = _job(monkeypatch, NotPermitted("권한 없음"))
    assert run.status == "failed"
    assert _denied() == [("worker.denied", "forbidden", "job:t.entrance")]


@pytest.mark.django_db
def test_jobrun_needs_human_fails_with_code_and_alert(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, alerts: list[str]
) -> None:
    run, _ = _job(monkeypatch, NeedsHuman("모름"))
    assert (run.status, run.error) == ("failed", "needs_human:needs_human")
    assert alerts == ["worker job:t.entrance"]


@pytest.mark.django_db
def test_jobrun_config_error_fails_with_alert(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, alerts: list[str]
) -> None:
    run, _ = _job(monkeypatch, KitConfigError("키 없음"))
    assert (run.status, run.error) == ("failed", "KitConfigError: 키 없음")
    assert alerts == ["worker job:t.entrance"]


# --- 알림 받는 쪽 예외: 상태를 먼저 확정하고 받는 쪽 예외는 로그만 ---


@pytest.fixture
def broken_receivers() -> Iterator[None]:
    """`kit_ops_alert`·`kit_worker_denied` 받는 쪽이 터진다."""
    from sandcorp_kit.core.signals import kit_worker_denied

    def boom(sender: object, **_: object) -> None:
        raise RuntimeError("받는 쪽 버그")

    kit_ops_alert.connect(boom, weak=False)
    kit_worker_denied.connect(boom, weak=False)
    yield
    kit_ops_alert.disconnect(boom)
    kit_worker_denied.disconnect(boom)


def test_outbox_alert_receiver_exception_keeps_unknown(
    tenant: Tenant,
    clock: FixedClock,
    broken_receivers: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler = _Handler(raises=[NeedsHuman("응답 없음"), NeedsHuman("응답 없음")])
    with caplog.at_level(logging.ERROR, logger="sandcorp_kit.ops"):
        row = _outbox(tenant, handler, clock, picks=2)
    assert (row.status, row.attempts, handler.sends) == ("unknown", 1, 1)
    assert any("받는 쪽 예외" in r.getMessage() for r in caplog.records)


def test_outbox_denied_receiver_exception_keeps_dead(
    tenant: Tenant, clock: FixedClock, broken_receivers: None
) -> None:
    handler = _Handler(raises=[NotPermitted("권한 없음"), NotPermitted("권한 없음")])
    row = _outbox(tenant, handler, clock, picks=2)
    assert (row.status, row.attempts, handler.sends) == ("dead", 1, 1)


def test_outbox_gave_up_receiver_exception_keeps_dead(
    tenant: Tenant, clock: FixedClock, broken_receivers: None
) -> None:
    handler = _Handler(raises=[Transient("잠시")] * outbox.MAX_ATTEMPTS)
    row = _outbox(tenant, handler, clock, picks=outbox.MAX_ATTEMPTS, extra_steps=False)
    assert (row.status, row.attempts, handler.sends) == (
        "dead",
        outbox.MAX_ATTEMPTS,
        outbox.MAX_ATTEMPTS,
    )


@pytest.mark.django_db
def test_jobrun_alert_receiver_exception_still_fails(
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    broken_receivers: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger="sandcorp_kit.ops"):
        run, calls = _job(monkeypatch, NeedsHuman("모름"))
    assert (run.status, run.error, run.locked_until, calls) == (
        "failed",
        "needs_human:needs_human",
        None,
        1,
    )
    assert any("받는 쪽 예외" in r.getMessage() for r in caplog.records)


@pytest.mark.django_db
def test_jobrun_denied_receiver_exception_still_fails(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch, broken_receivers: None
) -> None:
    run, _ = _job(monkeypatch, NotPermitted("권한 없음"))
    assert (run.status, run.locked_until) == ("failed", None)
