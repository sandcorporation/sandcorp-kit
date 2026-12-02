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
  `confirm="app"` 이면 인자만 더하고 토큰은 `ToolContext.confirm_token` 으로 처리기에 넘긴다 —
  발급·소비·미리보기는 앱이 한다(키트는 처리기를 한 번만 부른다).
- `approval="human"` 이면 MCP 에서 실행하지 않는다. 검사를 지난 인자로 `kit_ai` 승인 큐에
  제안(`action` 키, 요청자 = 토큰 사용자, origin=mcp)을 만들고 `pending_approval` 을 돌려준다.
  handler 는 부르지 않는다. 승인·실행은 키트 웹 세션에서(spec/modules/ai.md 「승인 큐」).
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from pydantic import BaseModel

from sandcorp_kit.core.clock import Clock
from sandcorp_kit.core.ext.registry import Registry, code_identity
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope, is_scope

if TYPE_CHECKING:
    from sandcorp_kit.auth.tokens import AccessToken

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DIRECT_WRITE = re.compile(r"\.save\(|\.objects\.create\(|\.delete\(|\.update\(")


@dataclass(frozen=True, slots=True)
class ToolContext:
    """도구 호출 하나의 문맥. 앞 네 칸은 늘 있고, 뒤 셋은 기본값이 있어 네 칸만 줘도 만들어진다.

    `access`·`request`·`state` 는 로그·`repr` 에 찍지 않는다(토큰 정보·요청 본문이 새지 않게)."""

    principal: Principal
    tenant: Tenant | None
    clock: Clock
    request_id: str
    # 요청의 검증된 토큰(`request.kit_access_token`). 토큰 없이 주체가 정해졌으면 None.
    access: AccessToken | None = field(default=None, compare=False, repr=False)
    # 이 호출을 부른 요청. 요청 없는 입구(`handle` 직접 호출)는 None.
    request: HttpRequest | None = field(default=None, compare=False, repr=False)
    # 호출마다 새 dict — 배치 안 호출끼리도 공유하지 않는다. 도구·훅이 호출 하나의 결과를 적어 둔다.
    state: dict[str, object] = field(default_factory=dict, compare=False, repr=False)
    # `Tool.confirm="app"` 도구가 받은 `confirm_token` 인자(없으면 None). 그 밖의 도구는 늘 None.
    confirm_token: str | None = field(default=None, compare=False, repr=False)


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
    confirm: bool | Literal["app"] = False
    preview: Handler | None = None
    # `confirm="app"` 일 때 `confirm_token` 속성의 설명(앱이 준다). 비면 기본 문장.
    confirm_description: str = ""
    # 사람 승인 필요 도구 — 승인 큐 동작 키(`kit_ai` `@action`).
    approval: Literal["human"] | None = None
    action: str = ""

    def input_schema(self) -> dict[str, object]:
        schema = self.args.model_json_schema()
        schema["additionalProperties"] = False
        schema.pop("title", None)
        if self.confirm:
            properties = cast(dict[str, object], schema.setdefault("properties", {}))
            if self.confirm == "app":
                text = self.confirm_description or "앱이 정한 확인 토큰"
            else:
                text = "첫 호출이 돌려준 확인 토큰. 없으면 미리보기만 받는다"
            properties[CONFIRM_ARG] = {"type": "string", "description": text}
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


def _validate(name: str, entry: Tool) -> None:
    """필수 검증 — `register`·`replace`·`override` 가 모두 지난다(M0.1 「Registry」)."""
    if name != entry.name:
        raise ImproperlyConfigured(f"MCP 도구 키 {name!r} 와 이름 {entry.name!r} 가 다르다")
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
    if not (isinstance(entry.confirm, bool) or entry.confirm == "app"):
        raise ImproperlyConfigured(
            f"MCP 도구 {entry.name}: confirm 은 True·False·'app' 중 하나다 ({entry.confirm!r})"
        )
    if entry.confirm == "app" and entry.preview is not None:
        raise ImproperlyConfigured(
            f"MCP 도구 {entry.name}: confirm='app' 은 미리보기를 하지 않아 preview 를 둘 수 없다"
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


# 도구 이름 → 도구. 같은 이름·같은 처리 함수(모듈 재적재)면 메타데이터 갱신, 다르면 겹침.
TOOLS: Registry[str, Tool] = Registry(
    "mcp.tools",
    identity=lambda entry: (entry.name, code_identity(entry.handler)),
    validate=_validate,
)


def register(entry: Tool) -> Tool:
    return TOOLS.register(entry.name, entry)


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
    confirm: bool | Literal["app"] = False,
    preview: Handler | None = None,
    confirm_description: str = "",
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
                confirm_description=confirm_description,
                approval=approval,
                action=action,
            )
        )
        return handler

    return wrap


def all_tools() -> list[Tool]:
    return sorted(TOOLS.values(), key=lambda t: t.name)


def find(name: str) -> Tool | None:
    return TOOLS.get(name)


def visible(scopes: frozenset[str]) -> list[Tool]:
    """실효 스코프로 부를 수 있는 도구만."""
    return [t for t in all_tools() if has_scope(scopes, t.scope)]
