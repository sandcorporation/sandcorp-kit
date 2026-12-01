"""작업 선언 — `periodic`(spec/modules/jobs.md 「선언」)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from sandcorp_kit.jobs.cron import Cron, parse

if TYPE_CHECKING:
    from sandcorp_kit.core.models import Tenant

Missed = Literal["run_once", "skip"]
Scope = Literal["tenant", "global"]


@dataclass(frozen=True, slots=True)
class JobContext:
    """작업 본문이 받는 회차 정보. 외부 효과에는 `idempotency_key` 를 함께 넘긴다."""

    key: str
    tenant: Tenant | None
    scheduled_for: datetime
    attempt: int

    @property
    def idempotency_key(self) -> str:
        tenant = "*" if self.tenant is None else self.tenant.pk
        return f"job:{self.key}:{tenant}:{self.scheduled_for.isoformat()}"


# 본문은 다시 돌아도 같은 결과여야 한다(임대가 끝나면 다른 워커가 다시 돈다). 돌려준 값은
# `JobRun.output` 에 요약으로 남는다.
Body = Callable[[JobContext], object]


@dataclass(frozen=True, slots=True)
class Job:
    key: str
    cron: Cron
    cron_text: str
    func: Body
    missed: Missed
    timeout: timedelta
    scope: Scope
    retries: int

    @property
    def max_attempts(self) -> int:
        return self.retries + 1


_jobs: dict[str, Job] = {}


def periodic(
    key: str,
    *,
    cron: str = "0 2 * * *",
    tz: str = "Asia/Seoul",
    missed: Missed = "run_once",
    timeout: int = 600,
    scope: Scope = "tenant",
    retries: int = 0,
) -> Callable[[Body], Body]:
    """주기 작업을 등록한다. `scope="tenant"` 는 회차마다 `active` 테넌트마다 따로 돈다.

    같은 `key` 를 다른 함수로 다시 등록하면 `ValueError`(같은 함수면 그대로 — 모듈 재적재).
    """
    if missed not in ("run_once", "skip") or scope not in ("tenant", "global"):
        raise ValueError(f"periodic({key}): missed·scope 값이 틀렸다")
    if timeout < 1 or retries < 0:
        raise ValueError(f"periodic({key}): timeout ≥ 1, retries ≥ 0")
    parsed = parse(cron, tz)

    def register(func: Body) -> Body:
        found = _jobs.get(key)
        if found is not None and found.func is not func:
            name = getattr(func, "__qualname__", func)
            raise ValueError(f"작업 key 가 겹친다: {key} ({name})")
        _jobs[key] = Job(
            key=key,
            cron=parsed,
            cron_text=cron,
            func=func,
            missed=missed,
            timeout=timedelta(seconds=timeout),
            scope=scope,
            retries=retries,
        )
        return func

    return register


def get(key: str) -> Job | None:
    return _jobs.get(key)


def all_jobs() -> list[Job]:
    return sorted(_jobs.values(), key=lambda job: job.key)


def unregister(key: str) -> None:
    """시험용 — 등록을 지운다."""
    _jobs.pop(key, None)
