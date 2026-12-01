"""시험 도구(M0.1 「Registry」 시험) — `TESTING` 일 때만 열린다.

- `isolated()`: 초기 탐색 완료 상태(모든 Registry 항목·override, Slot 목록·override)를 사진 찍고
  되돌린다. 키트 `conftest.py` 가 autouse 로 감싼다.
- `unsealed()`: 봉인 뒤에도 시험이 자기 Slot·Registry 를 만들 수 있게 잠깐 연다(`isolated()` 가
  나갈 때 지운다).
- `for_this_test(REG.override(...))`: 시험이 끝날 때(`isolated()` 를 나갈 때)까지 들어가 있는다 —
  고정구·도우미가 `with` 블록 없이 등록부를 갈아 끼울 때.
- `accounts(slot, {어댑터: 옵션})`: 설정 `ADAPTERS` 한 자리 — 어댑터마다 `default` 계정 하나.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager

from sandcorp_kit.core.ext import health as _health
from sandcorp_kit.core.ext import registry as _registry
from sandcorp_kit.core.ext import slot as _slot
from sandcorp_kit.core.ext.registry import require_testing


@contextmanager
def isolated() -> Iterator[None]:
    require_testing("isolated()")
    registries = dict(_registry._REGISTRIES)
    states = {name: reg._snapshot() for name, reg in registries.items()}
    slots = dict(_slot._SLOTS)
    overrides = {name: list(s._overrides) for name, s in slots.items()}
    try:
        yield
    finally:
        _registry._REGISTRIES.clear()
        _registry._REGISTRIES.update(registries)
        for name, reg in registries.items():
            reg._restore(states[name])
        _slot._SLOTS.clear()
        _slot._SLOTS.update(slots)
        for name, s in slots.items():
            s._overrides[:] = overrides[name]
        _registry._unsealed[0] = False
        _health.forget()


@contextmanager
def unsealed() -> Iterator[None]:
    require_testing("unsealed()")
    before = _registry._unsealed[0]
    _registry._unsealed[0] = True
    try:
        yield
    finally:
        _registry._unsealed[0] = before


def for_this_test(override: AbstractContextManager[None]) -> None:
    require_testing("for_this_test()")
    override.__enter__()  # 닫기는 isolated() 가 층을 되돌리며 한다


type Accounts = dict[str, dict[str, dict[str, dict[str, object]]]]


def accounts(slot: str, options: Mapping[str, Mapping[str, object]]) -> Accounts:
    """`{"ADAPTERS": accounts("ai.provider", {"anthropic": {"API_KEY": "k"}})}` 처럼 쓴다.

    계정 `ID` 는 `<어댑터>-test`(비밀 아님), `TENANTS` 는 모두(`"*"`)."""
    return {
        slot: {
            adapter: {"default": {"ID": f"{adapter}-test", "TENANTS": "*", "OPTIONS": dict(found)}}
            for adapter, found in options.items()
        }
    }
