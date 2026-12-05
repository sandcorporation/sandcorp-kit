"""ImportJob·AiRun 전이표(M0.2 ②, Y08) — 표 = 벡터, 입구 표의 입구마다 성공·거부.

지금 동작의 경계(임대 정각·1ms, 만료 상태별, 확정 흐름, E3 회귀, 예약·정산·미정산 정리)는
`test_vectors_core_compat_import_ai.py` 의 호환 벡터가 맡는다. 여기는 전이표를 거치는지와 거부다.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.db.models import Q

from sandcorp_kit.ai import budget
from sandcorp_kit.ai.budget import AI_RUNS
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.sheets import importing
from sandcorp_kit.sheets.importing import IMPORT, ImportState
from sandcorp_kit.sheets.models import ImportJob
from sandcorp_kit.usage import service as usage_service
from sandcorp_kit.usage.models import UsageReservation
from sandcorp_kit.usage.values import Amounts
from tests.vectors import load

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
S = ImportJob.Status
R = AiRun.Status
LEASE = START + importing.COMMIT_LEASE
WHO = Principal(iss="kit", sub="u1", kind="user", via="web", user_id="1")


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


def _job(status: str, **fields: object) -> ImportJob:
    return ImportJob.objects.create(
        spec_key="students",
        file_hash=f"h-{status}",
        content=b"x",
        created_by="1",
        status=status,
        **fields,
    )


def _run(**fields: object) -> AiRun:
    run = AiRun(
        purpose="t",
        provider="fake",
        model="main",
        input_digest="d",
        month="2026-03",
        principal="1",
        principal_kind="user",
        **fields,
    )
    run.save(force_insert=True)
    return run


# --- 표 = 벡터 ---


@pytest.mark.parametrize(
    ("machine", "name"), [(IMPORT, "sheets/transitions.json"), (AI_RUNS, "ai/transitions.json")]
)
def test_table_matches_vector(machine: object, name: str) -> None:
    assert isinstance(machine, type(IMPORT))
    assert machine.as_table() == load(name)
    assert machine.problems() == []


def test_no_target_left_unmoved() -> None:
    from sandcorp_kit.core.transitions import UNMOVED

    assert UNMOVED == {}


# --- ImportJob 입구 ---


def test_import_created_only_validated() -> None:
    """업로드(HTTP) — `upload` 가 만드는 상태는 validated 뿐. 다른 상태로 만들면 거부."""
    job = ImportJob()
    IMPORT.check_initial(S.VALIDATED, job)
    assert job.status == S.VALIDATED
    for state in (S.UPLOADED, S.COMMITTING, S.COMMITTED, S.FAILED, S.EXPIRED):
        with pytest.raises(ImportState) as caught:
            IMPORT.check_initial(state, ImportJob())
        assert caught.value.code == "import_state"


def test_import_commit_edge(tenant: Tenant, clock: FixedClock) -> None:
    """확정(HTTP) — 표 밖 출발은 0행·`transition_or_raise` 는 409, guard 어긋남은 0행."""
    done = _job(S.COMMITTED)
    assert IMPORT.transition(ImportJob.objects, done.pk, "commit", locked_until=LEASE) == 0
    with pytest.raises(ImportState):
        IMPORT.transition_or_raise(ImportJob.objects, done.pk, "commit", locked_until=LEASE)
    held = _job(S.COMMITTING, locked_until=START + timedelta(milliseconds=1))
    assert (
        IMPORT.transition(ImportJob.objects, held.pk, "commit", locked_until=LEASE) == 0
    )  # where: 임대 유효
    ready = _job(S.VALIDATED)
    stale = Q(status=S.UPLOADED)
    assert (
        IMPORT.transition(ImportJob.objects, ready.pk, "commit", guard=stale, locked_until=LEASE)
        == 0
    )
    assert (
        IMPORT.transition(ImportJob.objects, ready.pk, "commit", guard=Q(status=S.VALIDATED)) == 1
    )
    ready.refresh_from_db()
    assert ready.status == S.COMMITTING
    with pytest.raises(ImportState):
        IMPORT.check(S.FAILED, "commit")


@pytest.mark.parametrize(
    ("edge", "start"),
    [
        ("finish", S.COMMITTING),
        ("revert", S.COMMITTING),
        ("fail", S.COMMITTING),
        ("expire", S.VALIDATED),
    ],
)
def test_import_edges_need_start_state(tenant: Tenant, edge: str, start: str) -> None:
    """확정 끝·되돌림·실패는 committing 에서만, 만료는 uploaded·validated 에서만(E3 #82)."""
    done = _job(S.COMMITTED)
    assert not IMPORT.can(S.COMMITTED, edge)
    assert IMPORT.transition(ImportJob.objects, done.pk, edge) == 0
    job = _job(start)
    assert IMPORT.transition(ImportJob.objects, job.pk, edge) == 1


def test_import_claim_raises_owner_mark(tenant: Tenant, clock: FixedClock) -> None:
    """잡을 때마다 `claims` 가 1 오른다 — 앞 주인의 끝 쓰기는 0행(E3 #82)."""
    job = _job(S.COMMITTING, locked_until=START)
    late = ImportJob.objects.get(pk=job.pk)
    assert importing._claim(job.pk).claims == job.claims + 1
    late.locked_until = LEASE  # 마감은 맞아도 표지가 다르다
    assert IMPORT.transition(ImportJob.objects, job.pk, "finish", guard=importing._mine(late)) == 0


def test_import_purge_uses_expire_only_for_open(tenant: Tenant, clock: FixedClock) -> None:
    """`purge_expired` — 만료 간선은 열린 상태(·임대가 끝난 committing)만, 끝 상태 불변, 임대가
    살아 있는 committing 은 건너뜀."""
    old = START - importing.retention() - timedelta(seconds=1)
    live = START + timedelta(minutes=5)
    jobs = {s: _job(s, created_at=old, locked_until=live) for s in S.values}
    assert importing.purge_expired() == len(S.values) - 1
    after = {j.status: j for j in (ImportJob.objects.get(pk=x.pk) for x in jobs.values())}
    assert sorted(after) == sorted([S.EXPIRED, S.COMMITTING, S.COMMITTED, S.FAILED])
    assert ImportJob.objects.filter(status=S.EXPIRED).count() == 3
    assert after[S.COMMITTING].purged_at is None


def test_import_purge_expires_committing_whose_lease_ended(
    tenant: Tenant, clock: FixedClock
) -> None:
    """보관 기간과 임대 마감이 모두 지난 committing(확정이 죽은 채 남음)의 원본을 지운다."""
    old = START - importing.retention() - timedelta(days=1)
    dead = _job(S.COMMITTING, created_at=old, locked_until=START - timedelta(days=1))
    assert importing.purge_expired() == 1
    dead.refresh_from_db()
    assert (dead.status, bytes(dead.content), dead.purged_at is not None) == (S.EXPIRED, b"", True)


# --- AiRun 입구 ---


def test_airun_created_only_pending_or_budget_exceeded() -> None:
    """한도 예약 — `reserve` 가 만드는 상태는 pending·budget_exceeded 뿐."""
    for state in (R.PENDING, R.BUDGET_EXCEEDED):
        AI_RUNS.check_initial(state)
    for state in (R.OK, R.REFUSED, R.ERROR):
        with pytest.raises(IllegalTransition):
            AI_RUNS.check_initial(state, AiRun())


def test_airun_double_settle_second_is_zero_rows(tenant: Tenant, clock: FixedClock) -> None:
    """제공자 응답·거절·오류(`settle`) — guard `settled_at IS NULL`, 둘째 정산은 0행."""
    run = _run()
    guard = Q(settled_at__isnull=True)
    first = AI_RUNS.transition(AiRun.objects, run.pk, "settle_ok", guard=guard, settled_at=START)
    second = AI_RUNS.transition(
        AiRun.objects, run.pk, "settle_error", guard=guard, settled_at=START
    )
    assert (first, second) == (1, 0)
    run.refresh_from_db()
    assert run.status == R.OK
    assert budget.settle(run, Decimal(1), R.ERROR) is False
    run.refresh_from_db()
    assert run.status == R.OK


def test_airun_settle_to_unknown_state_is_config_error(tenant: Tenant, clock: FixedClock) -> None:
    run = _run()
    with pytest.raises(KitConfigError):
        budget.settle(run, Decimal(0), R.PENDING)
    run.refresh_from_db()
    assert (run.status, run.settled_at) == (R.PENDING, None)


def _reserved() -> int:
    """호출 앞 예약 하나(요청 수만 — 데모 단가표에 있는 모델)."""
    return usage_service.reserve(
        WHO, call_type="ai.t", model="fake:demo-small", amounts=Amounts(requests=1)
    ).id


def test_airun_expired_reservation_settles_through_settle_error(
    tenant: Tenant, clock: FixedClock
) -> None:
    """미정산 예약 정리 — 만료 구독(`expire_run`)은 `settle_error` 로, 이미 정산된 행은 0행."""
    reservation = _reserved()
    run = _run(usage_reservation_id=reservation)
    amounts = {"requests": 1, "tokens": 0, "cost_usd": "0.000002"}
    budget.expire_run(tenant_id=str(tenant.pk), reservation=reservation, amounts=amounts)
    run.refresh_from_db()
    assert (run.status, run.cost_usd) == (R.ERROR, Decimal("0.000002"))
    assert run.settled_at is not None
    seen = run.settled_at
    budget.expire_run(tenant_id=str(tenant.pk), reservation=reservation, amounts=amounts)
    run.refresh_from_db()
    assert run.settled_at == seen  # 두 번째는 0행


@pytest.fixture
def live_tenant(transactional_db: None) -> Iterator[Tenant]:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 대체 금지 — PostgreSQL·MySQL 칸에서 돈다")
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


def test_airun_two_connections_settle_once(live_tenant: Tenant) -> None:
    """두 연결이 같은 실행을 동시에 정산 → 하나만 참(예약 행 먼저 잠금 + guard)."""
    reservation = usage_service.reserve(
        WHO, call_type="ai.t", model="fake:demo-small", amounts=Amounts(requests=1)
    )
    run = _run(usage_reservation_id=reservation.id)
    barrier = threading.Barrier(2)
    results: list[bool] = []
    errors: list[BaseException] = []

    def settle(status: str) -> None:
        try:
            with with_tenant(live_tenant):
                barrier.wait(5)
                results.append(
                    budget.settle(
                        AiRun.objects.get(pk=run.pk), Decimal(1), status, reservation=reservation
                    )
                )
        except BaseException as error:  # 스레드 오류를 본 스레드로 넘긴다
            errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=settle, args=(s,)) for s in (R.OK, R.ERROR)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not errors, errors
    assert sorted(results) == [False, True]
    assert UsageReservation.objects.get(pk=reservation.id).status == "settled"
