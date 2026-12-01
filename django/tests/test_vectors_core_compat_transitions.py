"""Outbox·JobRun 임대 호환 벡터(`spec/vectors/core/compat/transitions/`) — M0.2 ② 임대 표.

전이표로 옮기기 전에 찍은 지금 동작이다. 옮긴 뒤에도 같아야 한다(임대 의미는 바꾸지 않는다).
E2(#81) 회귀 사례는 지금 동작을 고정할 뿐이다 — #81 에서 바뀐다.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import WHOLE, JobRun, tenant_slot
from sandcorp_kit.jobs.registry import JobContext, periodic
from tests.vectors import load

OUTBOX = load("core/compat/transitions/outbox.json")
JOBRUN = load("core/compat/transitions/jobrun.json")
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.lease"

pytestmark = pytest.mark.django_db


def _params(items: list[dict[str, Any]]) -> list[Any]:  # Any: pytest.param
    return [pytest.param(item, id=item["name"]) for item in items]


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else START + timedelta(milliseconds=ms)


def _ms(value: datetime | None) -> int | None:
    return None if value is None else round((value - START) / timedelta(milliseconds=1))


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


class _Sender:
    def __init__(self, clock: FixedClock, advance_ms: int = 0) -> None:
        self.clock = clock
        self.advance_ms = advance_ms
        self.sent: list[str] = []

    def send(self, row: Outbox) -> None:
        self.sent.append(row.idempotency_key)
        if len(self.sent) == 1:
            self.clock.advance(self.advance_ms / 1000)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        pass


@pytest.fixture
def sender(clock: FixedClock) -> Iterator[_Sender]:
    handler = _Sender(clock)
    for_this_test(outbox.HANDLERS.override({TOPIC: handler}))
    yield handler


def _outbox_row(key: str, **fields: object) -> Outbox:
    return Outbox.objects.create(
        topic=TOPIC, idempotency_key=key, payload={}, created_at=START, **fields
    )


def test_outbox_lease_is_five_minutes() -> None:
    assert timedelta(milliseconds=OUTBOX["lease_ms"]) == outbox.LEASE


@pytest.mark.parametrize("case", _params(OUTBOX["claim"]))
def test_outbox_claim_boundary(clock: FixedClock, case: dict[str, Any]) -> None:
    row = _outbox_row(
        "k",
        status=case["status"],
        due_at=_at(case["due_ms"]),
        locked_until=_at(case["locked_ms"]),
        attempts=case["attempts"],
    )

    claimed = worker.claim("w1")

    expect = case["expect"]
    row.refresh_from_db()
    assert [r.pk for r, _ in claimed] == ([row.pk] if expect["claimed"] else [])
    if expect["claimed"]:
        assert claimed[0][1] is expect["reclaimed"]
    assert (row.status, row.attempts, _ms(row.locked_until)) == (
        expect["status"],
        expect["attempts"],
        expect["locked_ms"],
    )


@pytest.mark.parametrize("case", _params(OUTBOX["late_finish"]))
def test_outbox_late_finish_after_lease(
    clock: FixedClock, sender: _Sender, case: dict[str, Any]
) -> None:
    """E2(#81) 회귀 — 임대가 끝난 뒤의 마감 쓰기. 아무도 다시 집지 않았으면 쓴다."""
    _outbox_row("k", due_at=START)
    [(mine, _)] = worker.claim("w1")
    clock.advance(OUTBOX["lease_ms"] / 1000 + 0.001)
    if case["reclaimed_by_other"]:
        assert len(worker.claim("w2")) == 1

    written = worker._finish(mine, sender, Outbox.Status.DONE, "")

    row = Outbox.objects.get(pk=mine.pk)
    expect = case["expect"]
    assert (int(written), row.status, row.attempts) == (
        expect["written"],
        expect["status"],
        expect["attempts"],
    )


def test_outbox_batch_overrun_runs_without_recheck(clock: FixedClock, sender: _Sender) -> None:
    """E2(#81) 회귀 — 묶음의 첫 행이 임대를 넘겨도 둘째 행을 재확인 없이 보낸다."""
    case = OUTBOX["batch_overrun"]
    sender.advance_ms = case["advance_ms_in_first_send"]
    for key in case["keys"]:
        _outbox_row(key, due_at=START)

    worker.run_once("w1")

    rows = Outbox.objects.filter(topic=TOPIC).order_by("idempotency_key")
    assert sorted(sender.sent) == case["expect"]["sent"]  # 고정 시계: ULID 순서 무작위
    assert [r.status for r in rows] == case["expect"]["status"]


# --- JobRun ---


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    for_this_test(registry.JOBS.override({}, clear=True))


def test_jobrun_lease_margin() -> None:
    assert timedelta(milliseconds=JOBRUN["lease_margin_ms"]) == runner.LEASE_MARGIN


@pytest.mark.parametrize("case", _params(JOBRUN["claim"]))
def test_jobrun_claim_boundary(clock: FixedClock, jobs: None, case: dict[str, Any]) -> None:
    run = JobRun.objects.create(
        key="t.none",
        run_slot=WHOLE,
        scheduled_for=START,
        status=case["status"],
        locked_until=_at(case["locked_ms"]),
        attempts=case["attempts"],
    )

    claimed = runner.claim("w1")

    expect = case["expect"]
    run.refresh_from_db()
    assert [r.pk for r, _ in claimed] == ([run.pk] if expect["claimed"] else [])
    if expect["claimed"]:
        assert claimed[0][1] is expect["reclaimed"]
    assert (run.status, run.attempts) == (expect["status"], expect["attempts"])


@pytest.mark.parametrize("case", _params(JOBRUN["lease_length"]))
def test_jobrun_lease_length(clock: FixedClock, jobs: None, case: dict[str, Any]) -> None:
    if case["scope"] is not None:
        periodic("t.job", scope=case["scope"], timeout=case["timeout_s"])(_noop)
    tenant = None
    slot = WHOLE
    if case["slot"] == "tenant":
        from sandcorp_kit.core.models import Tenant

        tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        slot = tenant_slot(tenant.pk)
    run = JobRun.objects.create(
        key="t.job", run_slot=slot, tenant=tenant, scheduled_for=START, status="pending"
    )

    [(claimed, _)] = runner.claim("w1")

    assert claimed.pk == run.pk
    run.refresh_from_db()
    assert _ms(run.locked_until) == case["expect_ms"]


def _noop(run: JobContext) -> None:
    return None
