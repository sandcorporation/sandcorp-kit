"""JSON-RPC 메시지 처리(spec/modules/mcp.md 「프로토콜」).

메서드는 `initialize`·`ping`·`tools/list`·`tools/call`. HTTP 와 무관하다 —
전송(`http.py`)이 메시지마다 `handle` 을 부른다.

- 메서드 오류(모르는 메서드·인자)는 JSON-RPC `error`, 도구 실패는 `result.isError`.
- 스코프 밖 도구 호출은 `ScopeChallenge` — 단일 요청이면 전송이 HTTP 403 + `insufficient_scope`.
- 도구 호출마다 감사 1건(출처 `mcp`). 인자의 `secret` 이름 값은 `***`, 검사에 떨어진 인자는 키만.
  거부는 보안 기록.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from django.db import DEFAULT_DB_ALIAS, transaction
from pydantic import BaseModel, ValidationError

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import build, current_tenant_id, save
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.errors import InsufficientScope, KitError
from sandcorp_kit.core.logs import MASK, redact
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.mcp import conf
from sandcorp_kit.mcp.registry import Tool, ToolContext, ToolError, find, visible

log = logging.getLogger(__name__)

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_VERSION = SUPPORTED_VERSIONS[0]
# `MCP-Protocol-Version` 헤더가 없으면 이 판으로 본다(2025-06-18 규격 「Protocol Version Header」).
ASSUMED_VERSION = "2025-03-26"
# JSON-RPC 배치를 받는 판(2025-06-18 부터 배치가 빠졌다).
BATCH_VERSIONS = frozenset({"2025-03-26"})

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
FORBIDDEN = -32003

type Message = dict[str, object]
type Kind = Literal["request", "notification", "response", "invalid"]


def kind_of(message: object) -> Kind:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return "invalid"
    has_id = "id" in message
    if has_id and (isinstance(message["id"], bool) or not isinstance(message["id"], str | int)):
        return "invalid"
    if "method" in message:
        if not isinstance(message["method"], str):
            return "invalid"
        return "request" if has_id else "notification"
    if has_id and ("result" in message or "error" in message):
        return "response"
    return "invalid"


def error(message_id: object, code: int, text: str, data: object = None) -> Message:
    body: dict[str, object] = {"code": code, "message": text}
    if data is not None:
        body["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": body}


def _result(message_id: object, result: Mapping[str, object]) -> Message:
    return {"jsonrpc": "2.0", "id": message_id, "result": dict(result)}


class ScopeChallenge(Exception):
    """스코프 밖 도구. `response` 는 배치 안에서 쓸 JSON-RPC 오류."""

    def __init__(self, scope: str, response: Message) -> None:
        super().__init__(scope)
        self.scope = scope
        self.response = response


@dataclass(frozen=True, slots=True)
class Session:
    """한 HTTP 요청의 호출 문맥."""

    context: ToolContext
    version: str


def handle(message: Message, session: Session) -> Message | None:
    """요청 하나에 대한 응답. 알림·응답이면 None."""
    kind = kind_of(message)
    if kind == "invalid":
        return error(None, INVALID_REQUEST, "Invalid Request")
    if kind != "request":
        return None
    message_id = message["id"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        return error(message_id, INVALID_PARAMS, "params must be an object")
    method = cast(str, message["method"])
    if method == "initialize":
        return _result(message_id, _initialize(params))
    if method == "ping":
        return _result(message_id, {})
    if method == "tools/list":
        tools = visible(session.context.principal.scopes)
        return _result(message_id, {"tools": [t.describe() for t in tools]})
    if method == "tools/call":
        return _call(message_id, params, session)
    return error(message_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _initialize(params: Mapping[str, object]) -> dict[str, object]:
    asked = params.get("protocolVersion")
    version = asked if isinstance(asked, str) and asked in SUPPORTED_VERSIONS else LATEST_VERSION
    result: dict[str, object] = {
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": conf.server_info(),
    }
    if conf.instructions():
        result["instructions"] = conf.instructions()
    return result


def _invalid_args(message_id: object, fields: Mapping[str, list[str]]) -> Message:
    return error(
        message_id,
        INVALID_PARAMS,
        "invalid_args",
        {"error": "invalid_args", "fields": dict(fields)},
    )


def _parse_args(entry: Tool, arguments: Mapping[str, object]) -> BaseModel | dict[str, list[str]]:
    allowed = set(entry.args.model_fields)
    extra = sorted(set(arguments) - allowed)
    if extra:  # 허용 목록 밖 필드는 버리지 않고 거부한다
        return {name: ["invalid_args"] for name in extra}
    try:
        return entry.args.model_validate(dict(arguments))
    except ValidationError as failure:
        fields: dict[str, list[str]] = {}
        for item in failure.errors():
            name = ".".join(str(part) for part in item["loc"]) or "arguments"
            fields.setdefault(name, []).append("invalid_args")
        return fields


def _call(message_id: object, params: Mapping[str, object], session: Session) -> Message:
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return error(message_id, INVALID_PARAMS, "name and arguments are required")
    entry = find(name)
    if entry is None:
        return error(message_id, INVALID_PARAMS, f"Unknown tool: {name}", {"error": "unknown_tool"})
    principal = session.context.principal
    if not has_scope(principal.scopes, entry.scope):
        record_security(
            entry.scope, "scope", meta={"tool": name, "via": "mcp", "outcome": "denied"}
        )
        response = error(
            message_id,
            FORBIDDEN,
            "insufficient_scope",
            {"error": "insufficient_scope", "scope": entry.scope},
        )
        raise ScopeChallenge(entry.scope, response)
    started = time.monotonic()
    parsed = _parse_args(entry, cast(Mapping[str, object], arguments))
    if not isinstance(parsed, BaseModel):
        hidden = dict.fromkeys(
            cast(Mapping[str, object], arguments), MASK
        )  # 검사 전 값은 남기지 않는다
        _audit(entry, hidden, "invalid_args", started, "invalid_args")
        return _invalid_args(message_id, parsed)
    shown = parsed.model_dump(mode="json")  # SecretStr 등은 가려진 값으로
    try:
        with transaction.atomic():
            value = entry.handler(session.context, parsed)
    except ToolError as failure:
        _audit(entry, shown, "tool_error", started, failure.code)
        return _result(message_id, _tool_error(failure.code, failure.message))
    except InsufficientScope as failure:  # 서비스 함수 안의 객체 규칙 거부(보안 기록은 이미 남았다)
        _audit(entry, shown, "denied", started, failure.code)
        return _result(message_id, _tool_error(failure.code, str(failure)))
    except KitError as failure:
        _audit(entry, shown, "tool_error", started, failure.code)
        return _result(message_id, _tool_error(failure.code, str(failure)))
    except Exception:
        log.exception("MCP 도구 %s 실패", name)
        _audit(entry, shown, "tool_error", started, "internal_error")
        return _result(message_id, _tool_error("internal_error", "도구 실행 중 오류가 났다"))
    _audit(entry, shown, "ok", started, None)
    return _result(message_id, _tool_result(value))


def _tool_result(value: object) -> dict[str, object]:
    serialize = conf.result_serializer()
    if serialize is not None:
        value = serialize(value)
    text = json.dumps(value, ensure_ascii=False, default=str)
    result: dict[str, object] = {"content": [{"type": "text", "text": text}], "isError": False}
    if isinstance(value, dict):
        result["structuredContent"] = json.loads(text)
    return result


def _tool_error(code: str, message: str) -> dict[str, object]:
    return {
        "content": [{"type": "text", "text": message}],
        "structuredContent": {"error": code, "message": message},
        "isError": True,
    }


def _audit(
    entry: Tool, args: Mapping[str, object], outcome: str, started: float, code: str | None
) -> None:
    """도구 호출 감사 1건 — 업무 트랜잭션 밖이라 도구가 실패해도 남는다."""
    meta: dict[str, object] = {
        "tool": entry.name,
        "args": redact(dict(args)),
        "outcome": outcome,
        "ms": int((time.monotonic() - started) * 1000),
    }
    if code is not None:
        meta["error"] = code
    event = build(
        kind=AuditEvent.Kind.CHANGE,
        action="mcp.tool.called",
        result=AuditEvent.Result.OK if outcome == "ok" else AuditEvent.Result.ERROR,
        target_type="kit_mcp.tool",
        target_id=entry.name,
        meta=meta,
        tenant_id=current_tenant_id(),
    )
    save(event, DEFAULT_DB_ALIAS)
