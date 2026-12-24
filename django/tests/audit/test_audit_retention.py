"""보관 기간(`AUDIT.RETENTION`) — 지나간 행 파기, 사슬의 닻, 그 밖의 길은 막힘, 점검·작업·명령."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from io import StringIO
from itertools import count
from typing import Any

import pytest
from booking.models import Student
from django.conf import settings
from django.core.checks import run_checks
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from sandcorp_kit.audit import chain, retention
from sandcorp_kit.audit.history import history
from sandcorp_kit.audit.models import AuditChainHead, AuditEvent, AuditImmutable
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.jobs.registry import get as registered

pytestmark = pytest.mark.django_db

OLD = datetime(2024, 1, 1, tzinfo=UTC)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


@contextmanager
def _audit(*, chained: bool = True, span: object = "365d") -> Iterator[None]:
    section = {"HASH_CHAIN": chained, "RETENTION": span}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUDIT": section}):
        yield


_phones = count()


def _write(tenant: Tenant, at: datetime, rows: int, *, chained: bool = True) -> None:
    """`at` 시각의 업무 변경 기록 `rows` 건."""
    with _audit(chained=chained), use_clock(FixedClock(at)), with_tenant(tenant):
        for _ in range(rows):
            Student.objects.create(name="가상 학생", phone=f"010-0000-{next(_phones):04d}")


def _purge(batch: int = 1000) -> retention.Purged:
    with use_clock(FixedClock(NOW)):
        return retention.purge_expired(batch=batch)


def _verify() -> str:
    out = StringIO()
    call_command("kit_audit_verify", stdout=out)
    return out.getvalue()


def _broken() -> str:
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("kit_audit_verify", stdout=out)
    return out.getvalue()


def _left() -> list[tuple[int | None, datetime]]:
    return list(AuditEvent.objects.order_by("at", "chain_seq").values_list("chain_seq", "at"))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def test_without_the_setting_nothing_is_deleted_and_nothing_is_queried(hanbit: Tenant) -> None:
    _write(hanbit, OLD, 2)
    with _audit(span=None), CaptureQueriesContext(connection) as queries:
        assert _purge() == retention.Purged()
    assert queries.captured_queries == []
    assert AuditEvent.objects.count() == 2


@pytest.mark.parametrize("chained_now", [True, False])
def test_chained_rows_are_cut_from_the_front_and_verify_passes(
    hanbit: Tenant, chained_now: bool
) -> None:
    """사슬에 든 행은 지금 `HASH_CHAIN` 을 껐어도 앞에서부터 자르고 닻을 옮긴다."""
    _write(hanbit, OLD, 3)
    _write(hanbit, NOW, 2)
    third = AuditEvent.objects.get(chain_seq=3)

    with _audit(chained=chained_now):
        assert _purge() == retention.Purged(removed=3)

    name = f"change:{hanbit.pk}"
    head = AuditChainHead.objects.get(pk=name)
    assert (head.anchor_seq, head.anchor_hash, head.last_seq) == (3, third.row_hash, 5)
    assert [seq for seq, _ in _left()] == [4, 5]
    assert _verify() == f"ok {name} 2\n"

    _write(hanbit, NOW, 1)
    assert _verify() == f"ok {name} 3\n"


def test_a_fully_expired_chain_keeps_its_numbering(hanbit: Tenant) -> None:
    _write(hanbit, OLD, 2)
    with _audit():
        assert _purge().removed == 2
    name = f"change:{hanbit.pk}"
    assert _verify() == f"ok {name} 0\n"

    _write(hanbit, NOW, 1)
    assert [seq for seq, _ in _left()] == [3]
    assert _verify() == f"ok {name} 1\n"


@pytest.mark.parametrize("chained", [True, False])
def test_the_row_exactly_at_the_cutoff_is_kept(hanbit: Tenant, chained: bool) -> None:
    cutoff = NOW - timedelta(days=365)
    _write(hanbit, cutoff - timedelta(seconds=1), 1, chained=chained)
    _write(hanbit, cutoff, 1, chained=chained)
    with _audit(chained=chained):
        assert _purge().removed == 1
    assert [at for _, at in _left()] == [cutoff]


def test_chain_switched_on_and_off_leaves_only_recent_rows(hanbit: Tenant) -> None:
    """사슬 번호가 있는 행과 없는 행이 섞인 표(켰다 껐다)."""
    _write(hanbit, OLD, 2, chained=True)
    _write(hanbit, OLD, 2, chained=False)
    _write(hanbit, NOW, 2, chained=True)
    _write(hanbit, NOW, 2, chained=False)

    with _audit(chained=False):
        assert _purge().removed == 4

    assert [at for _, at in _left()] == [NOW] * 4
    assert sorted(seq or 0 for seq, _ in _left()) == [0, 0, 3, 4]
    assert _verify() == f"ok change:{hanbit.pk} 2\n"


@pytest.mark.parametrize("chained", [True, False])
def test_rows_without_a_tenant_and_of_a_deleted_tenant_are_deleted(
    hanbit: Tenant, chained: bool
) -> None:
    gone = Tenant.objects.create(slug="dasom", name="다솜")
    with _audit(chained=chained), use_clock(FixedClock(OLD)):
        record_security("auth.denied", "no-tenant", global_row=True)
        record_security("auth.denied", "gone-tenant", tenant_id=gone.pk)
    _write(hanbit, OLD, 1, chained=chained)
    gone.delete()
    assert AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).count() == 2

    with _audit(chained=chained):
        assert _purge().removed == 3
        assert AuditEvent.objects.count() == 0
        if chained:
            assert "BROKEN" not in _verify()


@pytest.mark.parametrize("chained", [True, False])
def test_one_batch_per_transaction_until_nothing_is_left(hanbit: Tenant, chained: bool) -> None:
    _write(hanbit, OLD, 5, chained=chained)
    with _audit(chained=chained), CaptureQueriesContext(connection) as queries:
        assert _purge(batch=2).removed == 5
    deletes = [
        q for q in queries.captured_queries if q["sql"].replace("`", '"').startswith("DELETE")
    ]
    assert len(deletes) == 3


@pytest.mark.parametrize("chained", [True, False])
def test_an_interrupted_purge_keeps_finished_batches_and_resumes(
    hanbit: Tenant, chained: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(hanbit, OLD, 5, chained=chained)
    _write(hanbit, NOW, 1, chained=chained)
    real = models.QuerySet.delete
    calls: list[int] = []

    def stop_at_the_second_batch(queryset: Any) -> Any:  # Any: QuerySet.delete 대역
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("멈춤")
        return real(queryset)

    with _audit(chained=chained):
        with monkeypatch.context() as patch:
            patch.setattr(models.QuerySet, "delete", stop_at_the_second_batch)
            with pytest.raises(RuntimeError, match="멈춤"):
                _purge(batch=2)
        assert AuditEvent.objects.count() == 4  # 첫 묶음 2건만 지워졌다
        if chained:
            assert "BROKEN" not in _verify()

        assert _purge(batch=2).removed == 3
        assert AuditEvent.objects.count() == 1
        if chained:
            assert _verify() == f"ok change:{hanbit.pk} 1\n"


@pytest.mark.parametrize(
    ("tamper", "reason"),
    [("edit", "row_hash 가 내용과 다르다"), ("remove", "앞 행이 빠졌다")],
)
def test_purge_stops_at_a_broken_row_so_the_evidence_stays(
    hanbit: Tenant, tamper: str, reason: str
) -> None:
    _write(hanbit, OLD, 5)
    third = AuditEvent.objects.filter(chain_seq=3)
    if tamper == "edit":
        models.QuerySet.update(third, changes={"name": ["x", "y"]})
    else:
        models.QuerySet.delete(third)

    with _audit():
        done = _purge(batch=10)

    assert done == retention.Purged(removed=2, broken=(f"change:{hanbit.pk}",))
    assert reason in _broken()


def test_changes_after_a_purge_are_still_detected(hanbit: Tenant) -> None:
    _write(hanbit, OLD, 2)
    _write(hanbit, NOW, 3)
    with _audit():
        _purge()

    middle = AuditEvent.objects.filter(chain_seq=4)
    before = middle.values("changes").get()["changes"]
    models.QuerySet.update(middle, changes={"name": ["x", "y"]})
    assert "row_hash 가 내용과 다르다" in _broken()
    models.QuerySet.update(middle, changes=before)

    models.QuerySet.delete(middle)
    assert "앞 행이 빠졌다" in _broken()


def test_removing_the_first_kept_row_by_hand_is_detected(hanbit: Tenant) -> None:
    """닻 바로 뒤 행을 몰래 지워도 닻과 이어지지 않는다."""
    _write(hanbit, OLD, 2)
    _write(hanbit, NOW, 2)
    with _audit():
        _purge()
    models.QuerySet.delete(AuditEvent.objects.filter(chain_seq=3))
    assert "앞 행이 빠졌다" in _broken()


def test_verify_running_across_a_purge_is_not_a_break(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(hanbit, OLD, 2)
    _write(hanbit, NOW, 1)
    real = chain._verify_one
    ran: list[bool] = []

    def purge_after_the_head_was_read(*args: Any) -> Any:  # Any: _verify_one 대역
        if not ran:
            ran.append(True)
            _purge()
        return real(*args)

    with _audit():
        monkeypatch.setattr(chain, "_verify_one", purge_after_the_head_was_read)
        assert _verify() == f"ok change:{hanbit.pk} 1\n"


def test_history_after_a_purge_shows_what_is_left(hanbit: Tenant) -> None:
    with _audit(), with_tenant(hanbit):
        with use_clock(FixedClock(OLD)):
            kim = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        with use_clock(FixedClock(NOW)):
            kim.name = "가상 학생 둘"
            kim.save()
    with _audit():
        _purge()
    with with_tenant(hanbit):
        assert [(item["action"], item["at"]) for item in history(kim)] == [
            ("student.updated", "2026-01-01T00:00:00.000000Z")
        ]


@pytest.mark.parametrize(
    "operation",
    [
        lambda rows, row: row.save(),
        lambda rows, row: row.save(update_fields=["action"]),
        lambda rows, row: row.delete(),
        lambda rows, row: rows.delete(),
        lambda rows, row: rows.update(action="x"),
        lambda rows, row: rows.bulk_update([row], ["action"]),
        lambda rows, row: rows.update_or_create(pk=row.pk, defaults={"action": "x"}),
        lambda rows, row: rows.bulk_create(
            [row], update_conflicts=True, update_fields=["action"], unique_fields=["id"]
        ),
    ],
)
def test_there_is_no_other_way_to_change_or_delete(hanbit: Tenant, operation: Any) -> None:
    _write(hanbit, OLD, 1)
    row = AuditEvent.objects.get()
    with pytest.raises(AuditImmutable):
        operation(AuditEvent.objects.all(), row)
    assert AuditEvent.objects.values_list("row_hash", "action").get() == (row.row_hash, row.action)


@pytest.mark.parametrize("span", ["365", "0d", "1w", "", "100000y", 365, True])
def test_a_wrong_retention_is_a_setup_error(span: object) -> None:
    with _audit(span=span):
        assert "kit_audit.E004" in {m.id for m in run_checks()}
        with pytest.raises(KitConfigError):
            retention.purge_expired()


@pytest.mark.parametrize(("span", "days"), [("1d", 1), ("18m", 540), (" 2Y ", 730), (None, None)])
def test_retention_forms(span: str | None, days: int | None) -> None:
    with _audit(span=span):
        assert retention.retention() == (None if days is None else timedelta(days=days))
        assert "kit_audit.E004" not in {m.id for m in run_checks()}


def test_the_daily_job_is_global_and_purges(hanbit: Tenant) -> None:
    job = registered("audit.events.purge")
    assert job is not None
    assert (job.scope, job.cron.hours, job.cron.minutes) == ("global", (3,), (50,))
    _write(hanbit, OLD, 2)
    with _audit(), use_clock(FixedClock(NOW)):
        context = JobContext(key=job.key, tenant=None, scheduled_for=NOW, attempt=1)
        assert job.func(context) == "purged=2 broken=0"


def test_the_command_purges_reports_and_fails_on_a_broken_chain(hanbit: Tenant) -> None:
    def run() -> str:
        out = StringIO()
        with use_clock(FixedClock(NOW)):
            call_command("kit_audit_purge", stdout=out)
        return out.getvalue()

    _write(hanbit, OLD, 3)
    with _audit(span=None):
        assert "지우지 않는다" in run()
    assert AuditEvent.objects.count() == 3

    models.QuerySet.update(AuditEvent.objects.filter(chain_seq=2), action="x")
    with _audit(), pytest.raises(CommandError, match="끊긴 사슬 1개") as raised:
        run()
    assert raised.value.returncode == 1
    assert AuditEvent.objects.count() == 2
