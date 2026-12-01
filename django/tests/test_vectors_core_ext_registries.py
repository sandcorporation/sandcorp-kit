"""키트 등록부 벡터(`spec/vectors/core/ext/registries.json`) — identity·validate·봉인(M0.1 X03).

표본은 앱 적재 때 등록된 항목 하나(데모·시험 앱 포함)다. Spring S01 이 같은 벡터로 돈다.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import types
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from pydantic import BaseModel

from sandcorp_kit.ai import actions, rules
from sandcorp_kit.core import events, ops, outbox, transitions
from sandcorp_kit.core.ext import Registry
from sandcorp_kit.core.ext.errors import RegistryConflict
from sandcorp_kit.core.ext.testing import unsealed
from sandcorp_kit.jobs import registry as jobs
from sandcorp_kit.mcp import registry as mcp
from sandcorp_kit.sheets import spec as sheets
from tests.kit_testapp.models import TICKET
from tests.vectors import Case, cases, load

VECTOR = load("core/ext/registries.json")


def reloaded[F: Callable[..., Any]](func: F) -> F:  # Any: 아무 함수
    """모듈 재적재 흉내 — 새 함수 객체, 같은 `(__module__, __qualname__)`."""
    assert isinstance(func, types.FunctionType)
    again = types.FunctionType(
        func.__code__, func.__globals__, func.__name__, func.__defaults__, func.__closure__
    )
    again.__qualname__, again.__module__ = func.__qualname__, func.__module__
    assert again is not func
    return again  # type: ignore[return-value]


def other(*args: object, **kwargs: object) -> bool:
    return True


def writes(ctx: object, args: object) -> None:
    ctx.booking.save()  # type: ignore[attr-defined]  # 모델 직접 저장(쓰기 도구 금지)


class Reserved(BaseModel):
    confirm_token: str = ""


class Bad:
    """send·lookup·failed 가 없는 처리기."""


# 등록부 이름 → (등록부, 표본 키)
def _sample(name: str) -> tuple[Registry[Any, Any], Any]:  # Any: 등록부마다 형식이 다르다
    if name == "tools":
        return mcp.TOOLS, next(iter(mcp.TOOLS))
    if name == "actions":
        return actions.ACTIONS, next(iter(actions.ACTIONS))
    if name == "operators":
        return rules.OPERATORS, "contains"
    if name == "handlers":
        return outbox.HANDLERS, events.TOPIC
    if name == "jobs":
        return jobs.JOBS, next(iter(jobs.JOBS))
    if name == "sheets":
        return sheets.SHEETS, "students"
    if name == "machines":
        return transitions.MACHINES, ("kit_testapp.Ticket", "status")
    if name == "ops":
        return ops.OPS, "testapp.limit"
    assert name == "subscribers"
    return events.SUBSCRIBERS, ("sheets.import.committed", "demo.import_summary")


def _reload(name: str, value: Any) -> Any:  # Any: 등록부 값
    """같은 identity, 메타데이터만 다름."""
    if name == "tools":
        return dataclasses.replace(value, handler=reloaded(value.handler), description="갱신")
    if name == "actions":
        return dataclasses.replace(value, execute=reloaded(value.execute), description="갱신")
    if name == "operators":
        return reloaded(value)
    if name == "handlers":
        return copy.copy(value)
    if name == "jobs":
        return dataclasses.replace(value, func=reloaded(value.func), timeout=timedelta(9))
    if name == "sheets":
        return dataclasses.replace(value, title="갱신")
    if name == "machines":
        return copy.copy(value)
    if name == "ops":
        return dataclasses.replace(value, label="갱신")
    return dataclasses.replace(value, func=reloaded(value.func))


def _changed(name: str, before: Any, after: Any) -> bool:  # Any: 등록부 값
    if name in ("operators", "handlers", "machines"):
        return after is not before
    if name == "jobs":
        return bool(after.timeout == timedelta(9))
    if name in ("tools", "actions"):
        return bool(after.description == "갱신")
    if name in ("sheets",):
        return bool(after.title == "갱신")
    if name == "ops":
        return bool(after.label == "갱신")
    return after is not before


def _other(name: str, value: Any) -> Any:  # Any: 등록부 값
    """같은 키, 다른 identity."""
    if name == "tools":
        return dataclasses.replace(value, handler=other)
    if name == "actions":
        return dataclasses.replace(value, execute=other)
    if name == "operators":
        return other
    if name == "handlers":
        return outbox.FunctionHandler(other)  # type: ignore[arg-type]  # 아무 함수
    if name == "jobs":
        return dataclasses.replace(value, func=other)
    if name == "sheets":
        return _other_model_sheet(value)
    if name == "ops":
        return dataclasses.replace(value, module="other.ops")
    if name == "machines":  # 같은 (모델, 열)에 간선 하나 더 — 다른 표
        changed = copy.copy(value)
        changed.edges = {**value.edges, "again": next(iter(value.edges.values()))}
        return changed
    assert name == "subscribers"
    return dataclasses.replace(value, func=other)


def _other_model_sheet(value: sheets.SheetSpec) -> sheets.SheetSpec:
    from booking.sheets import BOOKING_SHEET

    return dataclasses.replace(BOOKING_SHEET, key=value.key, save_row=value.save_row)


def _invalid(name: str, kind: str, key: Any, value: Any) -> tuple[Any, Any]:  # Any: 등록부 값
    if kind == "reserved_arg":
        return key, dataclasses.replace(value, args=Reserved)
    if kind == "vague_scope":
        return key, dataclasses.replace(value, scope="booking.*")
    if kind == "direct_write":
        return key, dataclasses.replace(value, handler=writes, read_only=False)
    if kind == "not_callable":
        return key, None
    if kind == "no_send":
        return key, Bad()
    if kind == "negative_retries":
        return key, dataclasses.replace(value, retries=-1)
    if kind == "no_save_row":
        return key, dataclasses.replace(value, save_row=None)
    if kind == "upsert_without_unique":
        return key, dataclasses.replace(value, key_fields=("name",))
    if kind == "terminal_edge":
        bad = copy.copy(value)
        bad.edges = {**value.edges, "revive": transitions.Edge({"done"}, "pending")}
        return key, bad
    if kind == "default_out_of_range":
        return key, dataclasses.replace(value, default=1000)
    if kind == "secret_name":
        return "testapp.api_key", dataclasses.replace(value, name="testapp.api_key")
    if kind == "unknown_event":
        return ("no.such.event", key[1]), dataclasses.replace(value, name="no.such.event")
    assert kind == "outside_subscribers_py"
    return key, dataclasses.replace(value, func=json.dumps)


@pytest.mark.parametrize("case", cases(VECTOR, {"registry", "op", "invalid", "via"}))
def test_registries_vector(case: Case) -> None:
    name, op, expect = case["registry"], case["op"], case["expect"]
    registry, key = _sample(name)
    before = registry[key]
    order = list(registry)
    if op == "late":
        with pytest.raises(Exception) as raised:
            registry.register(key, _reload(name, before))  # 봉인 뒤 다시 실행된 선언
        # 벡터의 갈래 이름 — 구현의 하위 클래스(`RegistrySealed` 등)도 그 갈래다
        assert expect["error"] in {c.__name__ for c in type(raised.value).__mro__}
        assert not isinstance(raised.value, RegistryConflict)
        return
    with unsealed():  # 앱 적재 때처럼
        _at_load(case, name, registry, key, before, order)


def _at_load(
    case: Case,
    name: str,
    registry: Registry[Any, Any],  # Any: 등록부마다 형식이 다르다
    key: Any,  # Any: 등록부 키
    before: Any,  # Any: 등록부 값
    order: list[Any],  # Any: 등록부 키
) -> None:
    op, expect = case["op"], case["expect"]
    if op == "reload":
        registry.register(key, _reload(name, before))
        assert _changed(name, before, registry[key])
        assert list(registry) == order
        return
    if op == "other":
        with pytest.raises(RegistryConflict) as raised:
            registry.register(key, _other(name, before))
        assert isinstance(raised.value, ValueError)
        assert registry[key] is before
        return
    if op == "replace_other":
        changed = _other(name, before)
        registry.register(key, changed, replace=True)
        assert registry[key] is changed
        return
    assert op == "invalid"
    bad_key, bad = _invalid(name, case["invalid"], key, before)
    with pytest.raises(Exception) as refused:
        if case["via"] == "register":
            registry.register(bad_key, bad)
        elif case["via"] == "replace":
            registry.register(bad_key, bad, replace=True)
        else:
            with registry.override({bad_key: bad}):
                pass
    assert expect["error"] in {c.__name__ for c in type(refused.value).__mro__}
    assert not isinstance(refused.value, RegistryConflict)
    assert registry[key] is before
    assert TICKET is transitions.MACHINES[("kit_testapp.Ticket", "status")]
