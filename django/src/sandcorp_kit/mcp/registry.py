"""도구 등록부 — `@tool`(spec/modules/mcp.md 「도구」).

```python
class ListArgs(BaseModel):
    q: str = ""

@tool(name="list_bookings", scope="booking.read", args=ListArgs, read_only=True)
def list_bookings(ctx: ToolContext, args: ListArgs) -> dict[str, object]: ...
```

- 인자는 pydantic 모델. 모델에 없는 키는 `invalid_args`(허용 목록 밖 필드를 조용히 버리지 않는다).
- 쓰기 도구(`read_only=False`)의 handler 는 업무 서비스 함수를 불러야 한다 — 본문에 모델
  `.save(`·`.objects.create(`·`.delete(`·`.update(` 가 있으면 등록 오류.
- `confirm=True` 면 인자 `confirm_token` 이 더해지고 2단계 확인을 거친다(confirm.py).
- `approval="human"` 이면 MCP 에서 실행하지 않는다. 검사를 지난 인자로 `kit_ai` 승인 큐에
  제안(`action` 키, 요청자 = 토큰 사용자, origin=mcp)을 만들고 `pending_approval` 을 돌려준다.
  handler 는 부르지 않는다. 승인·실행은 키트 웹 세션에서(spec/modules/ai.md 「승인 큐」).
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from django.core.exceptions import ImproperlyConfigured
from pydantic import BaseModel

from sandcorp_kit.core.clock import Clock
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope, is_scope

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DIRECT_WRITE = re.compile(r"\.save\(|\.objects\.create\(|\.delete\(|\.update\(")


@dataclass(frozen=True, slots=True)
class ToolContext:
    principal: Principal
    tenant: Tenant | None
    clock: Clock
    request_id: str


class ToolError(Exception):
    """도구 실패(`result.isError`). `code` 는 짧은 이름, `message` 는 사람에게 보일 문장."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


type Handler = Callable[[ToolContext, Any], object]  # Any: 도구마다 다른 인자 모델

CONFIRM_ARG = "confirm_token"


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    scope: str
    args: type[BaseModel]
    handler: Handler
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    title: str = ""
    extra: Mapping[str, object] = field(default_factory=dict)
    # 2단계 확인(confirm.py). `preview` 가 없으면 미리보기는 검사를 지난 인자 그대로.
    confirm: bool = False
    preview: Handler | None = None
    # 사람 승인 필요 도구 — 승인 큐 동작 키(`kit_ai` `@action`).
    approval: Literal["human"] | None = None
    action: str = ""

    def input_schema(self) -> dict[str, object]:
        schema = self.args.model_json_schema()
        schema["additionalProperties"] = False
        schema.pop("title", None)
        if self.confirm:
            properties = cast(dict[str, object], schema.setdefault("properties", {}))
            properties[CONFIRM_ARG] = {
                "type": "string",
                "description": "첫 호출이 돌려준 확인 토큰. 없으면 미리보기만 받는다",
            }
        return schema

    def annotations(self) -> dict[str, object]:
        return {
            "readOnlyHint": self.read_only,
            "destructiveHint": self.destructive,
            "idempotentHint": self.idempotent,
            "openWorldHint": False,
        }

    def describe(self) -> dict[str, object]:
        data: dict[str, object] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema(),
            "annotations": self.annotations(),
        }
        if self.title:
            data["title"] = self.title
        return data


_tools: dict[str, Tool] = {}


def register(entry: Tool) -> Tool:
    if not _NAME.fullmatch(entry.name):
        raise ImproperlyConfigured(f"MCP 도구 이름 형식: {entry.name!r}")
    if CONFIRM_ARG in entry.args.model_fields:
        raise ImproperlyConfigured(f"MCP 도구 {entry.name}: 인자 이름 {CONFIRM_ARG} 는 예약어")
    if not is_scope(entry.scope):
        raise ImproperlyConfigured(f"MCP 도구 {entry.name}: 구체 스코프가 아니다 {entry.scope!r}")
    if entry.approval is not None and (entry.approval != "human" or not entry.action):
        raise ImproperlyConfigured(
            f"MCP 도구 {entry.name}: approval='human' 은 action 키가 필요하다"
        )
    if entry.approval is not None and entry.confirm:
        raise ImproperlyConfigured(
            f"MCP 도구 {entry.name}: approval 과 confirm 은 함께 쓰지 않는다"
        )
    if not entry.read_only:
        try:
            source = inspect.getsource(entry.handler)
        except (OSError, TypeError):
            source = ""
        if _DIRECT_WRITE.search(source):
            raise ImproperlyConfigured(
                f"MCP 도구 {entry.name}: 쓰기는 업무 서비스 함수를 거쳐야 한다(모델 직접 저장 금지)"
            )
    known = _tools.get(entry.name)
    if known is not None and known.handler is not entry.handler:
        raise ImproperlyConfigured(f"MCP 도구 이름이 겹친다: {entry.name}")
    _tools[entry.name] = entry
    return entry


def tool[F: Handler](
    *,
    name: str,
    scope: str,
    args: type[BaseModel],
    description: str = "",
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
    title: str = "",
    confirm: bool = False,
    preview: Handler | None = None,
    approval: Literal["human"] | None = None,
    action: str = "",
) -> Callable[[F], F]:
    def wrap(handler: F) -> F:
        register(
            Tool(
                name=name,
                description=description or inspect.getdoc(handler) or name,
                scope=scope,
                args=args,
                handler=handler,
                read_only=read_only,
                destructive=destructive,
                idempotent=idempotent,
                title=title,
                confirm=confirm,
                preview=preview,
                approval=approval,
                action=action,
            )
        )
        return handler

    return wrap


def all_tools() -> list[Tool]:
    return sorted(_tools.values(), key=lambda t: t.name)


def find(name: str) -> Tool | None:
    return _tools.get(name)


def visible(scopes: frozenset[str]) -> list[Tool]:
    """실효 스코프로 부를 수 있는 도구만."""
    return [t for t in all_tools() if has_scope(scopes, t.scope)]


@contextmanager
def registered(*entries: Tool) -> Iterator[None]:
    """시험 전용 — 도구를 잠깐 더한다."""
    for entry in entries:
        register(entry)
    try:
        yield
    finally:
        for entry in entries:
            _tools.pop(entry.name, None)
