"""어댑터 health 호출 규칙(M0.1 「health」) — `kit_check --health`·`kit_watchdog` 가 쓴다.

- 대상: 자리마다 유효 바인딩(점검이 보는 키)과 설정 `ADAPTERS` 의 계정 — (자리, 어댑터, 계정 `ID`)로
  중복을 없앤다. 인스턴스는 공통 해석 경계(①–⑥)가 만든다. 경계에서 걸린 대상은 부르지 않고
  `unknown`(구성 오류는 `kit_check` 기본 몫).
- 호출 하나의 절대 기한 `DEADLINE`(3초) — 별도 데몬 스레드에서 돌리고 기한에 버린다(`down`).
  예외는 `down`(원인은 예외 이름만 — 비밀·본문 없음).
- 동시 `WORKERS`(4), 한 번의 전체 예산 `BUDGET`(20초) — 넘은 대상은 `unknown`.
- 같은 계정은 `REUSE`(15분) 안에 다시 부르지 않는다(마지막 결과). `degraded`(429)면 그 계정의 다음
  호출 간격을 두 배로(최대 `BACKOFF_MAX` 4시간).
- 기동(system check·WSGI·`kit_check` 기본)은 이것을 부르지 않는다.
"""

from __future__ import annotations

import datetime
import queue
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.ext import boundary
from sandcorp_kit.core.ext.adapter import Adapter, Health, HealthStatus
from sandcorp_kit.core.ext.errors import SlotMisconfigured
from sandcorp_kit.core.ext.slot import Slot, all_slots

DEADLINE = 3.0
BUDGET = 20.0
WORKERS = 4
REUSE = datetime.timedelta(minutes=15)
BACKOFF_MAX = datetime.timedelta(hours=4)

type Key = tuple[str, str, str]  # (자리, 어댑터, 계정 ID)


@dataclass(frozen=True, slots=True)
class Target:
    slot: str
    adapter: str
    alias: str
    account: str  # 계정 ID — 비밀 아님
    make: Callable[[], Adapter] | None  # None 이면 경계에서 걸렸다(`problem`)
    problem: str = ""

    @property
    def key(self) -> Key:
        return (self.slot, self.adapter, self.account)


@dataclass(frozen=True, slots=True)
class Result:
    slot: str
    adapter: str
    alias: str
    account: str
    health: Health
    reused: bool = False


@dataclass(frozen=True, slots=True)
class _Memo:
    health: Health
    next_at: datetime.datetime
    interval: datetime.timedelta


# 상태 백엔드 포트(`core.state`)로 옮기지 않았다 — 프로세스마다 자기 프로세스의 어댑터를 따로
# 점검한 결과(어댑터 객체는 프로세스에 있다)라 나눌 상태가 아니고, 다른 프로세스가 본 값을 쓰면
# 오히려 자기 어댑터의 상태를 놓친다. 그래서 redis 를 골라도 프로세스 사전 그대로다.
_memo: dict[Key, _Memo] = {}


def forget() -> None:
    """마지막 결과를 모두 버린다(시험)."""
    _memo.clear()


def targets() -> list[Target]:
    """모든 자리의 health 대상 — 바인딩 키와 `ADAPTERS` 계정, (자리, 어댑터, 계정 ID)로 하나씩."""
    found: dict[Key, Target] = {}
    for _, slot in sorted(all_slots().items()):
        for target in _slot_targets(slot):
            found.setdefault(target.key, target)
    return list(found.values())


def _slot_targets(slot: Slot[Any]) -> Iterable[Target]:
    try:
        keys = boundary.slot_keys(slot)
    except SlotMisconfigured as error:
        yield Target(slot.name, "-", "-", "-", None, str(error))
        return
    for key in keys:
        instance = slot.overridden(key)
        if instance is not None:  # 시험 override — 그 인스턴스를 그대로
            ref = instance.account
            yield Target(slot.name, ref.adapter, ref.alias, ref.id, _given(instance))
            continue
        try:
            choice = boundary.choose(slot, key)
            ref, _ = boundary.account(slot, choice.adapter, choice.alias)
        except SlotMisconfigured as error:
            yield Target(slot.name, "-", "-", key or "-", None, str(error))
            continue
        yield _target(slot, choice.adapter, choice.alias, ref.id)
    adapters = kit_settings().get("ADAPTERS", {})
    mine = (
        cast(Mapping[str, object], adapters).get(slot.name, {})
        if isinstance(adapters, Mapping)
        else {}
    )
    if not isinstance(mine, Mapping):
        return
    for adapter, accounts in sorted(cast(Mapping[str, object], mine).items()):
        if adapter not in slot.adapters or not isinstance(accounts, Mapping):
            continue  # 모르는 어댑터·형식 오류는 점검(E151) 몫
        for alias in sorted(cast(Mapping[str, object], accounts)):
            try:
                ref, _ = boundary.account(slot, adapter, str(alias))
            except SlotMisconfigured as error:
                yield Target(slot.name, adapter, str(alias), "-", None, str(error))
                continue
            yield _target(slot, adapter, str(alias), ref.id)


def _given(instance: Adapter) -> Callable[[], Adapter]:
    return lambda: instance


def _target(slot: Slot[Any], adapter: str, alias: str, ident: str) -> Target:
    def make() -> Adapter:
        return boundary.build(slot, adapter, alias)

    return Target(slot.name, adapter, alias, ident, make)


def run(
    found: Iterable[Target],
    *,
    deadline: float = DEADLINE,
    budget: float = BUDGET,
    workers: int = WORKERS,
) -> list[Result]:
    """대상마다 health 한 번(규칙은 머리말). 결과는 대상 순서대로."""
    started = time.monotonic()  # check_clock: allow — 기한·예산(벽시계 아님)
    order = list(found)
    results: dict[Key, Result] = {}
    due: list[tuple[Target, Adapter]] = []
    for target in order:
        memo = _memo.get(target.key)
        if target.make is None:
            results[target.key] = _result(target, Health(HealthStatus.UNKNOWN, target.problem))
        elif memo is not None and now() < memo.next_at:
            results[target.key] = _result(target, memo.health, reused=True)
        else:
            try:
                due.append((target, target.make()))
            except SlotMisconfigured as error:
                results[target.key] = _result(target, Health(HealthStatus.UNKNOWN, str(error)))
    done: queue.Queue[tuple[Key, Health]] = queue.Queue()
    running: dict[Key, tuple[Target, float]] = {}
    while due or running:
        clock = time.monotonic()  # check_clock: allow — 기한·예산
        if clock - started >= budget:
            break
        while due and len(running) < workers:
            target, instance = due.pop(0)
            running[target.key] = (target, clock)
            threading.Thread(
                target=_call, args=(target.key, instance, done), daemon=True, name="kit-health"
            ).start()
        wake = min([s + deadline for _, s in running.values()] + [started + budget])
        try:
            key, health = done.get(timeout=max(wake - clock, 0.0))
        except queue.Empty:
            pass
        else:
            if key in running:
                target, _ = running.pop(key)
                results[key] = _remember(target, health)
        clock = time.monotonic()  # check_clock: allow — 기한·예산
        for key, (target, begun) in list(running.items()):
            if clock - begun >= deadline:
                del running[key]  # 스레드는 버린다(데몬) — 늦은 답은 큐에 남아 무시된다
                results[key] = _remember(
                    target, Health(HealthStatus.DOWN, f"기한 {deadline:g}초 초과")
                )
    for target, _ in [*due, *running.values()]:
        results[target.key] = _result(target, Health(HealthStatus.UNKNOWN, "전체 예산 초과"))
    return [results[t.key] for t in order if t.key in results]


def _call(key: Key, instance: Adapter, done: queue.Queue[tuple[Key, Health]]) -> None:
    try:
        health = instance.health()
    except Exception as error:  # 예외 → down, 원인은 이름만
        health = Health(HealthStatus.DOWN, type(error).__name__)
    if not isinstance(health, Health):
        health = Health(HealthStatus.DOWN, "health() 가 Health 가 아닌 값을 돌려줬다")
    done.put((key, health))


def _result(target: Target, health: Health, *, reused: bool = False) -> Result:
    return Result(target.slot, target.adapter, target.alias, target.account, health, reused)


def _remember(target: Target, health: Health) -> Result:
    before = _memo.get(target.key)
    if health.status is HealthStatus.DEGRADED:
        interval = min((before.interval if before else REUSE) * 2, BACKOFF_MAX)
    else:
        interval = REUSE
    _memo[target.key] = _Memo(health, now() + interval, interval)
    return _result(target, health)
