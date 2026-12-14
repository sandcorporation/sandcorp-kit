"""예약 작업 실행 — 코어 워커 한 바퀴의 일거리(spec/modules/jobs.md 「실행」).

한 바퀴(`step`):
1. 계획 — 작업마다 지금까지 온 가장 늦은 회차의 부모·global 행을 `INSERT` 한다(유일 위반이면
   다른 워커가 이미 만든 것). 놓친 회차는 `missed` 정책으로 하나로 모으거나 `skipped` 로 남긴다.
2. 집기 — `pending`(재시도 대기가 끝난 것)과 임대가 끝난 `running` 을 `SKIP LOCKED` 로 집어
   임대를 걸고 커밋한다.
3. 실행 — 테넌트 작업의 부모 행은 `active` 테넌트마다 하위 행을 만들고(유일 위반은 넘김), 하위·
   global 행은 본문을 돈다(하위는 `with_tenant`). 결과 기록은 조건부 — 임대를 잃은 뒤의
   기록은 버린다.
4. 집계 — 하위가 모두 끝난 부모를 ok(모두 ok·skipped) 또는 failed 로 닫는다.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial

from django.db import IntegrityError, transaction
from django.db.models import F, Max, Q

from sandcorp_kit.core import lease, shutdown
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import default_tenant, with_tenant
from sandcorp_kit.core.errors import worker_outcome, worker_report
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import ops_scope
from sandcorp_kit.core.transitions import DONE, FAILED, LEASED, NOW, OPEN, Edge, StateMachine
from sandcorp_kit.jobs import registry
from sandcorp_kit.jobs.models import WHOLE, JobRun, tenant_slot
from sandcorp_kit.jobs.signals import run_failed

log = logging.getLogger("sandcorp_kit.jobs")
ops = logging.getLogger("sandcorp_kit.ops")

# `missed="skip"` 작업이 이만큼 늦게 알아챈 회차까지는 돈다(워커 재시작 같은 짧은 틈).
MISSED_GRACE = timedelta(minutes=5)
# 임대 = 작업 timeout + 이 여유. 부모 행(하위 만들기)은 여유만.
LEASE_MARGIN = timedelta(seconds=60)
# 본문이 예외로 끝난 뒤 다시 돌기까지의 간격.
RETRY_DELAY = timedelta(minutes=1)
BATCH = 20
# 종료 신호로 놓아준 `running` 행의 임대 끝 — 지금보다 이만큼 앞이라 다음 워커가 바로 집는다.
RELEASED_BEFORE = timedelta(seconds=1)

Status = JobRun.Status

# 상태 전이표(M0.2 ②). 임대(열·주인 표지 `attempts`·길이·회수 식)는 이 모듈의 헬퍼가 소유한다.
RUNS = StateMachine(
    JobRun,
    kinds={
        Status.PENDING: OPEN,
        Status.RUNNING: LEASED,
        Status.OK: DONE,
        Status.SKIPPED: DONE,
        Status.FAILED: FAILED,
        Status.TIMEOUT: FAILED,
    },
    initial={Status.PENDING, Status.SKIPPED},
    edges={
        # 집기 — 지금 `claim` 식 그대로. guard 는 잠금 조회로 읽은 상태·attempts.
        "start": Edge(
            {Status.PENDING, Status.RUNNING},
            Status.RUNNING,
            where=Q(status=Status.PENDING)
            & (Q(locked_until__isnull=True) | Q(locked_until__lte=NOW))
            | Q(status=Status.RUNNING, locked_until__lt=NOW),
        ),
        # 결과 — 하위·global 은 guard `_mine`. 부모 집계(`settle`)는 무임대 부모만.
        "retry": Edge({Status.RUNNING}, Status.PENDING),
        "ok": Edge({Status.RUNNING}, Status.OK),
        "fail": Edge({Status.RUNNING}, Status.FAILED),
        "timeout": Edge({Status.RUNNING}, Status.TIMEOUT),
        # 종료 신호로 놓아줌 — guard 는 주인 표지(+임대 있음). `release` 는 시작하지 않은 `pending`
        # 출신을 되돌리고(`attempts-1`), `lapse` 는 임대만 끝낸다(`running` 그대로 — 임대 만료).
        "release": Edge({Status.RUNNING}, Status.PENDING),
        "lapse": Edge({Status.RUNNING}, Status.RUNNING),
        "close_ok": Edge({Status.RUNNING}, Status.OK, where=Q(locked_until__isnull=True)),
        "close_failed": Edge({Status.RUNNING}, Status.FAILED, where=Q(locked_until__isnull=True)),
    },
)
_END_EDGES: dict[str, str] = {
    Status.OK: "ok",
    Status.FAILED: "fail",
    Status.TIMEOUT: "timeout",
}


@dataclass(slots=True)
class _Turn:
    """한 행의 이번 차례. `started` — 본문(또는 하위 만들기)에 들어갔다. 이 뒤에 끊기면 그 시도는
    셈에 들고 임대가 끝난 것처럼 다시 집힌다."""

    run: JobRun
    reclaimed: bool
    started: bool = False


def step(worker_id: str) -> int:
    """워커 한 바퀴의 jobs 몫. 계획·실행·집계한 행 수. 종료가 요청되면 새로 집지 않고 집어 둔 행
    가운데 시작하지 않은 것을 놓아준다. 시간이 되어 끊기면(`Interrupted`) 도는 행도 놓아주고
    그대로 올린다."""
    if shutdown.requested():
        return 0
    count = plan()
    left: list[tuple[JobRun, bool]] = []
    current: _Turn | None = None
    stopping = False
    try:
        with shutdown.shield():
            left = claim(worker_id)
        while left and not shutdown.requested():
            with (
                shutdown.shield()
            ):  # 꺼낸 행은 left 에서 빠지는 순간 current 에 든다 — 그 사이엔 안 끊는다
                run, reclaimed = left.pop(0)
                current = _Turn(run, reclaimed)
            _keep(left)
            process(run, reclaimed, current)
            current = None
            count += 1
        return count if shutdown.requested() else count + settle()
    except shutdown.Interrupted:
        stopping = True
        shutdown.acknowledge()
        shutdown.reset_connections()  # 질의 도중에 끊겼을 수 있다 — 놓아주기는 새 연결로
        raise
    finally:
        # 종료로 멈출 때만 놓아준다 — 그 밖의 예외는 임대 만료가 맡는다(종료 요청 없는 동작 그대로)
        if (stopping or shutdown.requested()) and (left or current is not None):
            _hand_back(left, current)


def _hand_back(left: Sequence[tuple[JobRun, bool]], current: _Turn | None) -> None:
    """종료로 멈추며 집어 둔 행을 놓아준다. 이미 끊김을 받았으니 더는 끊기지 않고, 포기 상한
    (`Abandoned`)만 걸린다. 실패해도 종료를 막지 않는다(임대가 끝나면 다음 워커가 집는다)."""
    shutdown.acknowledge()
    if shutdown.abandoned():
        return
    try:
        if current is not None:
            release(current.run, reclaimed=current.reclaimed, started=current.started)
        for run, reclaimed in left:
            release(run, reclaimed=reclaimed, started=False)
    except Exception:
        log.exception("jobs: 종료 신호 때 집어 둔 행을 놓아주지 못했다 — 임대가 끝나면 다시 집힌다")


def release(run: JobRun, *, reclaimed: bool, started: bool) -> int:
    """종료 신호로 이 행의 임대를 놓아준다 — 내가 아직 임대한 행(`status=running AND
    attempts=<집을 때 값> AND locked_until IS NOT NULL`)만 바꾸는 한 번의 조건부 UPDATE. 남이
    집었거나 끝난 행, 임대를 이미 푼 부모(집계 대기)는 건드리지 않는다. 바뀐 행 수.

    - 시작하지 않은 `pending` 출신: `pending`·임대 비움·`attempts-1`(시도 셈에서 뺀다). 재시도
      대기가 끝난 행이라 바로 집힌다.
    - 시작하지 않은 `running`(다시 집힌) 출신: 집기 전 모습 그대로 `running`·임대 끝 — `attempts-1`.
    - 본문에 들어간 행: `running`·임대 끝, `attempts` 는 그대로 — 임대 만료와 같다(결과 모름 규칙:
      다시 집으면 본문을 다시 돈다. `attempts > retries+1` 이면 돌지 않고 `timeout`)."""
    guard = _mark(run) & Q(locked_until__isnull=False)
    ended = now() - RELEASED_BEFORE
    if started:
        return RUNS.transition(JobRun.objects, run.pk, "lapse", guard=guard, locked_until=ended)
    fields: dict[str, object] = {"attempts": F("attempts") - 1}
    if run.attempts <= 1:  # 이 집기가 처음 — 시작 시각도 되돌린다
        fields["started_at"] = None
    if reclaimed:
        return RUNS.transition(
            JobRun.objects, run.pk, "lapse", guard=guard, locked_until=ended, **fields
        )
    return RUNS.transition(
        JobRun.objects, run.pk, "release", guard=guard, locked_until=None, **fields
    )


def _keep(rest: Sequence[tuple[JobRun, bool]]) -> None:
    """아직 차례가 오지 않은 행의 임대를 이어 준다 — 앞 본문이 오래 걸려도 남에게 넘어가지 않게."""
    lease.keep(JobRun.objects, ((r.pk, _mark(r), _lease_length(r)) for r, _ in rest))


# --- 계획 ---


def plan(at: datetime | None = None) -> int:
    at = at or now()
    made = 0
    for job in registry.all_jobs():
        latest = job.cron.previous(at)
        if latest is None:
            continue
        last = JobRun.objects.filter(key=job.key, run_slot=WHOLE).aggregate(m=Max("scheduled_for"))
        if last["m"] is not None and last["m"] >= latest:
            continue
        late = at - latest
        if job.missed == "skip" and late > MISSED_GRACE:
            run = create_run(job.key, WHOLE, latest, status=Status.SKIPPED, output="missed")
        else:
            run = create_run(job.key, WHOLE, latest)
        made += run is not None
    return made


def create_run(
    key: str,
    run_slot: str,
    scheduled_for: datetime,
    *,
    tenant: Tenant | None = None,
    parent: JobRun | None = None,
    status: str = Status.PENDING,
    output: str = "",
) -> JobRun | None:
    """회차 행 하나를 `INSERT` 한다. 같은 `(key, run_slot, scheduled_for)` 가 있으면 None."""
    run = JobRun(
        key=key,
        run_slot=run_slot,
        scheduled_for=scheduled_for,
        tenant=tenant,
        parent=parent,
        output=output,
        finished_at=now() if status == Status.SKIPPED else None,
    )
    RUNS.check_initial(status, run)  # 첫 상태를 검사하고 그 행에 채운다
    try:
        with transaction.atomic():
            run.save(force_insert=True)
    except IntegrityError:
        return None
    return run


# --- 집기 ---


def claim(
    worker_id: str, *, only: Q | None = None, limit: int = BATCH
) -> list[tuple[JobRun, bool]]:
    """돌 행을 집는다. (행, 다시 집힘 여부) — 다시 집힌 행은 앞 워커가 죽었거나 멈췄다."""
    at = now()
    ready = Q(status=Status.PENDING) & (Q(locked_until__isnull=True) | Q(locked_until__lte=at))
    ready |= lease.expired(Status.RUNNING, at)
    claimed = []
    with transaction.atomic():
        query = JobRun.objects.select_for_update(skip_locked=True).filter(ready)
        if only is not None:
            query = query.filter(only)
        for run in query.order_by("scheduled_for", "id")[:limit]:
            reclaimed = run.status == Status.RUNNING
            fields = {
                "locked_until": at + _lease_length(run),
                "attempts": run.attempts + 1,
                "started_at": run.started_at or at,
            }
            guard = Q(status=run.status, attempts=run.attempts)
            if RUNS.transition(JobRun.objects, run.pk, "start", guard=guard, **fields):
                RUNS.mirror(run, "start", **fields)
                claimed.append((run, reclaimed))
    log.debug("%s: jobs %d건 집음", worker_id, len(claimed))
    return claimed


# --- 실행 ---


def _lease_length(run: JobRun) -> timedelta:
    """본문 있는 등록 작업은 여유 + 시간 한도, 부모(테넌트 전체)·미등록은 여유만."""
    job = registry.get(run.key)
    if job is None or (job.scope == "tenant" and run.run_slot == WHOLE):
        return LEASE_MARGIN
    return LEASE_MARGIN + job.timeout


def process(run: JobRun, reclaimed: bool, turn: _Turn | None = None) -> None:
    # 본문 직전에 임대를 다시 확인하고 늘린다. 이미 끝났으면 손대지 않는다(E2 #81).
    until = lease.renew(JobRun.objects, run.pk, _mark(run), _lease_length(run))
    if until is None:
        log.warning("작업 %s: 차례가 왔을 때 임대가 끝나 있었다 — 건너뜀", run)
        return
    run.locked_until = until
    shutdown.checkpoint()  # 미뤄 둔 끊김은 시작하기 전에 올린다(시작하지 않은 회차로 놓는다)
    job = registry.get(run.key)
    if job is None:
        _finish(run, Status.FAILED, error=f"등록되지 않은 작업: {run.key}")
        return
    if job.scope == "tenant" and run.run_slot == WHOLE:
        if turn is not None:
            turn.started = True
        _fan_out(run)
        return
    if reclaimed and run.attempts > job.max_attempts:
        _finish(run, Status.TIMEOUT, error="임대 만료 — 본문이 끝나지 않았다")
        return
    if turn is not None:
        turn.started = True
    started = now()
    context = registry.JobContext(run.key, run.tenant, run.scheduled_for, run.attempts)
    try:
        with _scope(run):
            result = job.func(context)
    except Exception as error:  # 본문 오류는 무엇이든 기록한다(워커는 계속 돈다)
        outcome = worker_outcome(error, phase="run")
        log.warning("작업 %s 실패(%d/%d): %s", run, run.attempts, job.max_attempts, outcome.error)
        if outcome.action == "retry" and run.attempts < job.max_attempts:
            _again(run, outcome.error)
        else:
            _finish(run, Status.FAILED, error=outcome.error)
        shutdown.notify(  # 상태 확정 뒤 — 느린 수신자가 종료를 붙들지 못한다
            f"작업 {run.pk}({run.key}) 운영 알림",
            partial(worker_report, error, outcome, source=f"job:{run.key}"),
        )
        return
    elapsed = now() - started
    output = "" if result is None else str(result)
    if elapsed > job.timeout:
        _finish(run, Status.TIMEOUT, error=f"{elapsed} > {job.timeout}", output=output)
    else:
        _finish(run, Status.OK, output=output)


@contextmanager
def _scope(run: JobRun) -> Iterator[None]:
    """테넌트 문맥 + 운영 설정 스냅숏(`ops_scope`) — 행 하나마다 새로."""
    with ops_scope(), nullcontext() if run.tenant is None else with_tenant(run.tenant):
        yield


def _tenants() -> Iterable[Tenant]:
    if tenancy() == "single":
        return [default_tenant()]
    return Tenant.objects.filter(status=Tenant.Status.ACTIVE).order_by("pk")


def _fan_out(parent: JobRun) -> None:
    """부모 행: 테넌트마다 하위 행을 만든다(다시 집혀도 같은 결과). 임대를 풀고 집계를 기다린다."""
    for tenant in _tenants():
        create_run(
            parent.key,
            tenant_slot(tenant.pk),
            parent.scheduled_for,
            tenant=tenant,
            parent=parent,
        )
    # 상태는 그대로(running) — 임대만 푼다.
    with shutdown.shield():
        JobRun.objects.filter(Q(pk=parent.pk, status=Status.RUNNING) & _mine(parent)).update(
            locked_until=None
        )


def _mark(run: JobRun) -> Q:
    """주인 표지 — 임대를 다른 워커에게 잃었으면(`attempts` 증가) 맞는 행이 없다."""
    return Q(status=Status.RUNNING, attempts=run.attempts)


def _mine(run: JobRun) -> Q:
    """주인 조건 — 표지 AND 마감(`locked_until >= now`, 쓰는 순간의 now)(E2 #81)."""
    return lease.held(_mark(run))


def _again(run: JobRun, error: str) -> None:
    with shutdown.shield():
        RUNS.transition(
            JobRun.objects,
            run.pk,
            "retry",
            guard=_mine(run),
            locked_until=now() + RETRY_DELAY,
            error=error[:2000],
        )


def _finish(run: JobRun, status: str, *, error: str = "", output: str = "") -> bool:
    with shutdown.committing(
        f"작업 {run.pk}({run.key}) 끝 상태 {status}"
    ):  # 쓰기·커밋은 끊지 않는다
        changed = RUNS.transition(
            JobRun.objects,
            run.pk,
            _END_EDGES[status],
            guard=_mine(run),
            locked_until=None,
            finished_at=now(),
            error=error[:2000],
            output=output[:2000],
        )
        if changed and status in (Status.FAILED, Status.TIMEOUT):
            run.refresh_from_db()
            ops.error("작업 %s %s: %s", run, status, error)
            shutdown.notify(  # 끊기면 사건만 빠진다(끝 상태는 커밋된다) — 빠진 사건은 로그에 남는다
                f"작업 {run.pk}({run.key}) jobs.run.failed 사건",
                lambda: emit(  # 전역 실행(tenant 없음)은 전역 사건
                    "jobs.run.failed",
                    payload={"run": run.pk},
                    aggregate=run,
                    tenant=run.tenant,
                    signal=run_failed,
                    sender=JobRun,
                    signal_kwargs={"run": run},
                ),
                atomic=True,
            )
    return bool(changed)


# --- 집계 ---


def settle() -> int:
    """하위가 모두 끝난 부모를 닫는다. 닫은 수."""
    closed = 0
    parents = JobRun.objects.filter(
        run_slot=WHOLE, status=Status.RUNNING, locked_until__isnull=True
    )
    for parent in parents:
        counts: dict[str, int] = {}
        for status in parent.children.values_list("status", flat=True):
            counts[status] = counts.get(status, 0) + 1
        if counts.get(Status.PENDING) or counts.get(Status.RUNNING):
            continue
        bad = counts.get(Status.FAILED, 0) + counts.get(Status.TIMEOUT, 0)
        summary = " ".join(f"{k}={counts[k]}" for k in sorted(counts)) or "tenants=0"
        changed = RUNS.transition(
            JobRun.objects,
            parent.pk,
            "close_failed" if bad else "close_ok",
            finished_at=now(),
            output=summary,
            error=f"하위 실패 {bad}건" if bad else "",
        )
        closed += changed
    return closed


# --- 운영 ---


def run_now(key: str, worker_id: str, at: datetime | None = None) -> JobRun:
    """`kit_jobs run <key>` — 지금 시각의 회차를 만들고 끝날 때까지 이 프로세스에서 돈다."""
    if registry.get(key) is None:
        raise LookupError(f"등록되지 않은 작업: {key}")
    scheduled_for = (at or now()).replace(microsecond=0)
    root = create_run(key, WHOLE, scheduled_for)
    if root is None:
        root = JobRun.objects.get(key=key, run_slot=WHOLE, scheduled_for=scheduled_for)
    only = Q(pk=root.pk) | Q(parent=root)
    for _ in range(1000):
        claimed = claim(worker_id, only=only)
        for (run, reclaimed), rest in lease.turns(claimed):
            _keep(rest)
            process(run, reclaimed)
        settle()
        root.refresh_from_db()
        if root.done or not claimed:
            break
    return root
