"""임대 마감 경합(E2 #81) — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

앞 워커(w1)가 묶음 첫 행을 처리하는 동안 임대가 끝나고, 다른 워커(w2)가 뒤쪽 행을 다시 집어
처리한다. 앞 워커는 뒤쪽 행 차례에 임대를 다시 확인해 손대지 않아야 한다 — 행마다 효과 한 번.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.db import connection

from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import WHOLE, JobRun
from sandcorp_kit.jobs.registry import JobContext, periodic

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.lease.race"
WAIT = 5

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


class _Gate:
    """첫 효과 안에서 멈춘다 — 그동안 시계를 밀고 다른 워커를 돌린다."""

    def __init__(self) -> None:
        self.inside = threading.Event()
        self.go = threading.Event()
        self.effects: list[str] = []
        self.lock = threading.Lock()

    def hit(self, key: str) -> None:
        with self.lock:
            self.effects.append(key)
            first = len(self.effects) == 1
        if first:
            self.inside.set()
            assert self.go.wait(WAIT)


class _Handler:
    def __init__(self, gate: _Gate) -> None:
        self.gate = gate

    def send(self, row: Outbox) -> None:
        self.gate.hit(row.idempotency_key)

    def lookup(self, row: Outbox) -> outbox.Seen:
        with self.gate.lock:
            seen = row.idempotency_key in self.gate.effects
        return outbox.Seen.DONE if seen else outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        pass


def _in_thread(target: object) -> threading.Thread:
    def run() -> None:
        try:
            target()  # type: ignore[operator]
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_outbox_late_worker_skips_tail_row_reclaimed_by_other(clock: FixedClock) -> None:
    gate = _Gate()
    outbox.register(TOPIC, _Handler(gate))
    try:
        for key in ("a", "b"):
            Outbox.objects.create(
                topic=TOPIC, idempotency_key=key, payload={}, created_at=START, due_at=START
            )
        first = _in_thread(lambda: worker.run_once("w1"))
        assert gate.inside.wait(WAIT)
        clock.advance(outbox.LEASE.total_seconds() + 1)
        other = worker.run_once("w2")  # 두 행 모두 만료 회수 — 하나는 lookup DONE, 하나는 보낸다
        gate.go.set()
        first.join(WAIT)
        assert not first.is_alive()
    finally:
        outbox._handlers.pop(TOPIC, None)

    assert sorted(gate.effects) == ["a", "b"]  # 행마다 한 번
    assert other.done == 2
    assert set(Outbox.objects.values_list("status", flat=True)) == {"done"}


def test_jobrun_late_worker_skips_tail_run_reclaimed_by_other(
    clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "_jobs", {})
    gate = _Gate()

    def body(run: JobContext) -> None:
        gate.hit(run.key)

    for key in ("t.a", "t.b"):
        periodic(key, scope="global", timeout=30, retries=3)(body)
        JobRun.objects.create(key=key, run_slot=WHOLE, scheduled_for=START, status="pending")
    first = _in_thread(lambda: runner.step("w1"))
    assert gate.inside.wait(WAIT)
    clock.advance(runner.LEASE_MARGIN.total_seconds() + 30 + 1)
    runner.step("w2")  # 두 회차 모두 만료 회수 — 앞 회차는 다시 돌고 뒤 회차도 돈다
    gate.go.set()
    first.join(WAIT)
    assert not first.is_alive()

    # 앞 워커가 잡고 있던 회차는 다시 돌고(본문 둘), 뒤 회차는 한 번.
    # 고정 시계라 어느 쪽이 앞인지는 무작위다.
    assert sorted(Counter(gate.effects).values()) == [1, 2]
    assert set(JobRun.objects.values_list("status", flat=True)) == {"ok"}


class _FlakyLookup:
    """첫 조회는 일시 실패, 그 뒤로는 「이미 닿음」 — 앞 시도가 실제로 닿았던 행."""

    def __init__(self) -> None:
        self.lookups = 0
        self.sends = 0

    def send(self, row: Outbox) -> None:
        self.sends += 1

    def lookup(self, row: Outbox) -> outbox.Seen:
        self.lookups += 1
        if self.lookups == 1:
            raise RuntimeError("조회 실패")
        return outbox.Seen.DONE

    def failed(self, row: Outbox, error: str) -> None:
        pass


def test_outbox_lookup_failure_then_other_worker_looks_up_first(clock: FixedClock) -> None:
    """E1(#80) — 재집기 뒤 조회가 일시 실패한 행을 다른 워커(다른 연결)가 집어도
    lookup 부터 한다."""
    handler = _FlakyLookup()
    outbox.register(TOPIC, handler)
    try:
        row = Outbox.objects.create(
            topic=TOPIC,
            idempotency_key="k",
            payload={},
            created_at=START,
            due_at=START,
            status=Outbox.Status.SENDING,
            attempts=1,
            locked_until=START,
        )
        clock.advance(1)
        assert worker.run_once("w1").retried == 1
        clock.advance(3600)
        thread = _in_thread(lambda: worker.run_once("w2"))
        thread.join(WAIT)
        assert not thread.is_alive()
    finally:
        outbox._handlers.pop(TOPIC, None)

    row.refresh_from_db()
    assert (row.status, handler.lookups, handler.sends) == ("done", 2, 0)
