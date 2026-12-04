"""등록부 보존 벡터(`spec/vectors/core/compat/registry/`) — M0.1 X03.

공개 선언·조회만 쓴다. 벡터는 X03 이전 전 코드(모듈 수준 사전)로 찍었다 — 그때와 다른 것은
등록부를 비우는 `_isolated` 뿐이다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from pydantic import BaseModel

from sandcorp_kit.ai import actions, rules
from sandcorp_kit.core import events, outbox
from sandcorp_kit.jobs import registry as jobs
from sandcorp_kit.mcp import registry as mcp
from sandcorp_kit.sheets import spec as sheets
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/registry/lookup.json")
EVENT = "sheets.import.committed"


class NoArgs(BaseModel):
    pass


def one(*args: object) -> bool:
    return True


def two(*args: object) -> bool:
    return True


VALUES: dict[str, Callable[..., bool]] = {"one": one, "two": two}
HANDLERS = {name: outbox.FunctionHandler(func) for name, func in VALUES.items()}  # type: ignore[arg-type]


@contextmanager
def _isolated(name: str) -> Iterator[None]:
    with (
        mcp.TOOLS.override({}, clear=True),
        actions.ACTIONS.override({}, clear=True),
        rules.OPERATORS.override({}),
        outbox.HANDLERS.override({}),
        jobs.JOBS.override({}, clear=True),
        events.SUBSCRIBERS.override({}, clear=True),
    ):
        yield


def _register(name: str, key: str, value: str) -> None:
    func = VALUES[value]
    if name == "tools":
        mcp.tool(name=key, scope="booking.read", args=NoArgs, read_only=True)(func)
    elif name == "actions":
        actions.action(key, scope="booking.read")(func)
    elif name == "operators":
        rules.operator(key)(func)
    elif name == "handlers":
        outbox.register(key, HANDLERS[value])
    elif name == "jobs":
        jobs.periodic(key, scope="global")(func)
    else:
        assert name == "subscribers"
        events.subscriber(EVENT, group=key)(func)  # type: ignore[arg-type]  # 아무 함수


def _keys(name: str) -> list[str]:
    if name == "tools":
        return [t.name for t in mcp.all_tools()]
    if name == "actions":
        return [a.key for a in actions.all_actions()]
    if name == "jobs":
        return [j.key for j in jobs.all_jobs()]
    assert name == "subscribers"
    return events.groups_for(EVENT)


def _lookup(name: str, key: str) -> object:
    if name == "tools":
        return mcp.find(key)
    if name == "actions":
        return actions.find(key).key
    if name == "operators":
        return {"matches": rules.matches([{"field": "f", "op": key, "value": 1}], {"f": 1})}
    if name == "handlers":
        found = outbox.handler_for(key)
        return None if found is None else next(n for n, h in HANDLERS.items() if h is found)
    if name == "jobs":
        return jobs.get(key)
    assert name == "sheets"
    return sheets.registered(key)


@pytest.mark.parametrize("case", cases(VECTOR, {"registry", "steps", "lookup"}))
def test_registry_compat_vector(case: Case) -> None:
    name, expect = case["registry"], case["expect"]
    with _isolated(name):
        steps = case.get("steps", [])
        for index, (key, value) in enumerate(steps):
            if "error" in expect and index == len(steps) - 1:
                with pytest.raises(Exception) as raised:
                    _register(name, key, value)
                assert expect["error"] in {c.__name__ for c in type(raised.value).__mro__}
            else:
                _register(name, key, value)
        if "keys" in expect:
            assert _keys(name) == expect["keys"]
        if "lookup" not in case:
            return
        if expect.get("error") == "UnknownAction":
            with pytest.raises(actions.UnknownAction):
                _lookup(name, case["lookup"])
        elif "matches" in expect:
            assert _lookup(name, case["lookup"]) == {"matches": expect["matches"]}
        else:
            assert _lookup(name, case["lookup"]) == expect["found"]
