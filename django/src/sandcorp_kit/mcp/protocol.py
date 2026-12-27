"""JSON-RPC 메시지 처리(spec/modules/mcp.md 「프로토콜」).

메서드는 `initialize`·`ping`·`tools/list`·`tools/call`. HTTP 와 무관하다 —
전송(`http.py`)이 메시지마다 `handle` 을 부른다.

- 메서드 오류(모르는 메서드·인자)는 JSON-RPC `error`, 도구 실패는 `result.isError`.
- 스코프 밖 도구 호출은 `ScopeChallenge` — 단일 요청이면 전송이 HTTP 403 + `insufficient_scope`.
  토큰에는 스코프가 있고 역할이 막은 것이면 챌린지 없이 `result.isError`(다시 동의받아도 같다).
- `confirm=True` 도구: 토큰 없이 부르면 미리보기 + `confirm_token`, 토큰을 실으면 검사 뒤 실행.
  `confirm="app"` 도구: 토큰을 `ToolContext.confirm_token` 으로 넘기고 처리기를 한 번 부른다.
- 도구 호출마다 감사 1건(출처 `mcp`). 인자의 `secret` 이름 값은 `***`, 검사에 떨어진 인자는 키만.
  거부는 보안 기록.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal, cast

from asgiref.sync import async_to_sync
from django.core.exceptions import ImproperlyConfigured
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DEFAULT_DB_ALIAS
from pydantic import BaseModel, SecretStr, ValidationError

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import build, current_tenant_id, save
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.resource import outside_scope_name
from sandcorp_kit.core.errors import (
    InsufficientScope,
    KitError,
    config_failure,
    error_body,
    tool_result,
)
from sandcorp_kit.core.logs import MASK, redact
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.mcp import conf, confirm
from sandcorp_kit.mcp.call_audit import STAGE_CALL, STAGE_PREVIEW, STAGE_PROPOSE, CallAudit
from sandcorp_kit.mcp.registry import CONFIRM_ARG, Tool, ToolContext, all_tools, find, visible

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

# 토큰에는 스코프가 있는데 역할이 막은 호출의 문장 — 스코프·역할 이름과 사람을 넣지 않는다.
ROLE_BLOCKED = "이 도구를 쓸 권한이 없다. 다시 연결해도 달라지지 않는다"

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
    """스코프 밖 도구. `response` 는 배치 안에서 쓸 JSON-RPC 오류, `name` 은 본문과 헤더에 함께
    싣는 스코프 이름(`outside_scope_name`, None 이면 싣지 않는다)."""

    def __init__(self, name: str | None, response: Message) -> None:
        super().__init__(name)
        self.name = name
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
        tools = _listed(session.context.principal.scopes)
        return _result(message_id, {"tools": [t.describe() for t in tools]})
    if method == "tools/call":
        return _call(message_id, params, session)
    return error(message_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _listed(scopes: frozenset[str]) -> list[Tool]:
    """`tools/list` 에 보일 도구 — `MCP["LIST"]`. 틀린 값은 가장 좁게(`visible`) 닫고 운영 알림."""
    try:
        policy = conf.list_policy()
    except ImproperlyConfigured as failure:
        config_failure("mcp-list", failure)
        policy = conf.LIST_VISIBLE
    return all_tools() if policy == conf.LIST_ALL else visible(scopes)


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


def _stage(entry: Tool, token: object) -> str:
    if entry.approval == "human":
        return STAGE_PROPOSE
    if entry.confirm is True and token is None:
        return STAGE_PREVIEW
    return STAGE_CALL


def _call(message_id: object, params: Mapping[str, object], session: Session) -> Message:
    name = params.get("name")
    arguments = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return error(message_id, INVALID_PARAMS, "name and arguments are required")
    entry = find(name)
    if entry is None:
        return error(message_id, INVALID_PARAMS, f"Unknown tool: {name}", {"error": "unknown_tool"})
    # 감사 설정은 여기서 한 번 읽는다 — 핸들러 전에, 쓰기가 실행된 뒤 설정 오류로 감사를 잃지 않게.
    policy = _audit_policy()
    started = time.monotonic()
    arguments = dict(cast(Mapping[str, object], arguments))
    token = arguments.pop(CONFIRM_ARG, None) if entry.confirm else None
    parsed = _parse_args(entry, arguments)
    if token is not None and not isinstance(token, str):
        parsed = {CONFIRM_ARG: ["invalid_args"]}
    app_token = cast("str | None", token) if entry.confirm == "app" else None
    # 호출마다 새 `state`(배치의 다른 호출과 나누지 않는다) — 처리기·미리보기·제안·훅이 같이 본다.
    context = replace(session.context, state={}, confirm_token=app_token)
    shown: Mapping[str, object] = {}
    view: dict[str, object]
    if isinstance(parsed, BaseModel):
        shown = parsed.model_dump(mode="json")  # SecretStr 등은 가려진 값으로
        view = _audited_args(entry, shown, policy)  # 감사로 가는 인자는 늘 제한을 거친 것
    else:
        view = dict.fromkeys(arguments, MASK)  # 검사 전 값은 목록에 있어도 남기지 않는다
    record = _Call(entry, context, view, started, policy, _stage(entry, token))
    record.begin()  # 스코프 검사보다 먼저 — 거부된 호출도 `finish` 를 받는다
    principal = context.principal
    if not has_scope(principal.scopes, entry.scope):
        record_security(
            entry.scope, "scope", meta={"tool": name, "via": "mcp", "outcome": "denied"}
        )
        record.end(
            "denied", "insufficient_scope", kit_row=False
        )  # 거부는 보안 기록만(키트 감사 행 없음)
        if _blocked_by_role(context, entry.scope):
            denied = InsufficientScope(ROLE_BLOCKED)  # 처리기 안의 스코프 거부와 같은 모양
            return _result(message_id, tool_result(denied, context.request).result)
        name = outside_scope_name(context.request, entry.scope)
        data = {"error": "insufficient_scope"} | ({} if name is None else {"scope": name})
        response = error(message_id, FORBIDDEN, "insufficient_scope", data)
        raise ScopeChallenge(name, response)
    if record.begin_failed:  # 호출 감사를 시작하지 못했다 — 도구를 실행하지 않는다
        record.fallback("audit_failed", "call_audit_failed", hook="begin_failed")
        return error(message_id, INTERNAL_ERROR, "Internal error")
    if not isinstance(parsed, BaseModel):
        record.end("invalid_args", "invalid_args")
        return _invalid_args(message_id, parsed)
    value: object
    # 도구를 트랜잭션으로 감싸지 않는다 — 쓰기의 원자성은 업무 서비스 함수가 정한다.
    # 감싸면 같은 연결에 쓰는 DB(SQLite)에서 서비스 안의 거부 보안 기록이 롤백에 쓸려 간다.
    try:
        if entry.approval == "human":  # 실행하지 않고 승인 큐로
            value = _propose(entry, context, parsed)
            outcome = "pending_approval"
        elif entry.confirm is True and token is None:
            value = _ask_confirm(entry, context, parsed, shown)
            outcome = "confirm_issued"
        else:
            if entry.confirm is True:  # 토큰은 실행 전에 쓴다 — 실행이 실패해도 다시 쓰지 못한다
                confirm.redeem(cast(str, token), entry.name, principal, _digest(parsed))
            value = _settle(entry.handler(context, parsed))
            outcome = "ok"
    except confirm.ConfirmRejected as failure:
        confirm.record_rejection(entry.name, failure)
        return _failed(message_id, record, failure)
    except KitError as failure:  # 객체 규칙 거부(InsufficientScope)의 보안 기록은 이미 남았다
        return _failed(message_id, record, failure)
    except ImproperlyConfigured as failure:  # 설정 오류 — 내용을 지우고 운영 로그·알림
        config_failure("mcp-tool", failure)
        record.end("tool_error", "internal_error")
        return _result(message_id, _internal_error())
    except Exception:
        log.exception("MCP 도구 %s 실패", name)
        record.end("tool_error", "internal_error")
        return _result(message_id, _internal_error())
    record.end(outcome, None)
    return _result(message_id, _tool_result(value))


def _blocked_by_role(context: ToolContext, scope: str) -> bool:
    """실효 스코프에 없는 `scope` 가 토큰에는 있나 — 막은 것이 역할이다.

    `access` 가 없거나(`PRINCIPAL_RESOLVER`) 테넌트 없는 주체(역할을 본 적이 없다)면 False —
    다시 동의받는 403 에 남긴다."""
    access = context.access
    if access is None or context.principal.tenant_id is None:
        return False
    return has_scope(access.scopes, scope)


def _settle(value: object) -> object:
    """코루틴 처리기·미리보기의 결과를 기다린다(동기 처리기는 값 그대로).

    동기 코드가 `async_to_sync` 로 코루틴을 돌린다 — async 길은 이 동기 경로를 작업
    스레드에서 부르므로 코루틴은 그 요청의 이벤트 루프에서 돈다. 이벤트 루프가 이미 도는 스레드에서
    동기 길을 불렀으면(루프를 막으면 데드락) 기다리지 않고 설정 오류로 거절한다."""
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        if inspect.iscoroutine(value):
            value.close()  # 안 기다린 코루틴 경고를 남기지 않는다
        raise ImproperlyConfigured(
            "코루틴 처리기는 이벤트 루프의 동기 길로 못 부른다 — router(asynchronous=True) 를 쓴다"
        )

    async def wait() -> object:
        return await value

    return async_to_sync(wait)()


def _propose(entry: Tool, context: ToolContext, parsed: BaseModel) -> dict[str, object]:
    from sandcorp_kit.ai import queue  # 사람 승인 도구는 kit_ai 가 깔려 있어야 한다

    proposal = queue.propose(
        context.principal,
        entry.action,
        payload=parsed.model_dump(mode="json"),
        origin="mcp",
    )
    return {"status": "pending_approval", "proposal_id": proposal.pk}


def _digest(parsed: BaseModel) -> str:
    """확인 토큰을 묶을 인자 해시 — 비밀 값도 원래 값으로(가린 값끼리는 같아 보인다)."""
    raw = {
        key: value.get_secret_value() if isinstance(value, SecretStr) else value
        for key, value in parsed.model_dump(mode="python").items()
    }
    return confirm.args_digest(raw)


def _ask_confirm(
    entry: Tool, context: ToolContext, parsed: BaseModel, shown: Mapping[str, object]
) -> dict[str, object]:
    preview = dict(shown) if entry.preview is None else _settle(entry.preview(context, parsed))
    token, expires = confirm.issue(entry.name, context.principal, _digest(parsed))
    return {
        "status": "confirm_required",
        "preview": preview,
        CONFIRM_ARG: token,
        "expires_at": expires.isoformat(),
        "next": f"같은 인자에 {CONFIRM_ARG} 를 실어 다시 부르면 실행한다",
    }


def _tool_result(value: object) -> dict[str, object]:
    serialize = conf.result_serializer()
    if serialize is not None:
        value = serialize(value)
    text = json.dumps(value, ensure_ascii=False, cls=DjangoJSONEncoder)
    result: dict[str, object] = {"content": [{"type": "text", "text": text}], "isError": False}
    if isinstance(value, dict):
        result["structuredContent"] = json.loads(text)
    return result


def _failed(message_id: object, record: _Call, error: KitError) -> Message:
    """키트 오류의 `isError` 결과(`errors.tool_result`)와 감사(클래스의 `audit`)."""
    failure = tool_result(error, record.context.request)
    record.end(failure.audit, failure.code)
    return _result(message_id, failure.result)


def _internal_error() -> dict[str, object]:
    """버그·설정 오류의 `isError` 결과 — 내용 없이 `internal_error` 만."""
    message = "도구 실행 중 오류가 났다"
    return {
        "content": [{"type": "text", "text": message}],
        "structuredContent": error_body("internal_error", message),
        "isError": True,
    }


def _size(value: object) -> int:
    """문자열 길이, 목록·사전 크기. 크기를 잴 수 없는 값(수·불리언·null)은 0 — 값을 안 새긴다."""
    if isinstance(value, str | list | tuple | dict | set | frozenset):
        return len(value)
    return 0


@dataclass(frozen=True)
class _AuditPolicy:
    """한 호출의 감사 설정 — 핸들러 전에 한 번 읽는다. 틀린 값은 가장 좁게 닫는다(검사를 건너뛴
    런타임에서도): `AUDIT_ARGS` 가 틀리면 모든 인자 키를 `{"len": n}` 으로, `AUDIT_READ_TOOLS` 가
    틀리면 읽기 도구 감사를 전부 남기고, `CALL_AUDIT` 이 틀리면 키트 감사 행으로 돌아간다.
    어느 쪽이든 운영 알림을 낸다 — 감사는 빠지지 않는다."""

    limits: Mapping[str, tuple[str, ...]] | None = None
    narrow_all: bool = False
    read_ratio: float = 1.0
    call_audit: CallAudit | None = None


def _audit_policy() -> _AuditPolicy:
    limits: Mapping[str, tuple[str, ...]] | None = None
    narrow_all = False
    read_ratio = 1.0
    call_audit: CallAudit | None = None
    try:
        limits = conf.audit_args()
    except ImproperlyConfigured as failure:
        narrow_all = True
        config_failure("mcp-tool", failure)
    try:
        read_ratio = conf.audit_read_tools()
    except ImproperlyConfigured as failure:
        config_failure("mcp-tool", failure)
    try:
        call_audit = conf.call_audit()
    except ImproperlyConfigured as failure:
        config_failure("mcp-call-audit", failure)
    return _AuditPolicy(limits, narrow_all, read_ratio, call_audit)


def _audited_args(
    entry: Tool, args: Mapping[str, object], policy: _AuditPolicy
) -> dict[str, object]:
    """감사로 가는 인자(키트 행의 `meta.args`, `CALL_AUDIT.begin` 의 `arguments`).
    `MCP["AUDIT_ARGS"]` 에 이 도구(없으면 `"*"`)의 항목이 있으면 목록의 키만 값을 남기고(그래도
    `secret` 은 가린다) 나머지는 `{"len": n}`. 항목이 없으면 지금처럼 전체. 설정이 틀렸으면 모든
    키를 `{"len": n}` 으로."""
    limits = policy.limits
    if policy.narrow_all:
        keep: tuple[str, ...] | None = ()
    else:
        keep = None if limits is None else limits.get(entry.name, limits.get(conf.AUDIT_ALL_ARGS))
    if keep is None:
        return cast(dict[str, object], redact(dict(args)))
    limited = {key: value if key in keep else {"len": _size(value)} for key, value in args.items()}
    return cast(dict[str, object], redact(limited))  # `secret` 이름은 모양과 무관하게 가린다


def _hook_failed(phase: str, failure: Exception) -> None:
    """`CALL_AUDIT` 훅이 실패했다 — 운영 알림(예외 클래스는 원인으로 이어 붙인다)."""
    wrapped = ImproperlyConfigured(
        f"MCP CALL_AUDIT.{phase} 가 {type(failure).__name__} 로 실패했다"
    )
    wrapped.__cause__ = failure
    config_failure("mcp-call-audit", wrapped)


@dataclass(slots=True)
class _Call:
    """호출 하나의 감사 — `CALL_AUDIT` 의 `begin`·`finish`, 없으면 키트 감사 행.

    호출 지점은 이 객체의 `end` 하나라 어느 길(성공·인자 거부·도구 오류·확인 거부·확인 발급·
    제안·스코프 거부)도 같은 규칙을 탄다."""

    entry: Tool
    context: ToolContext
    view: dict[str, object]  # 감사로 가도 되는 인자(제한을 거친 것) — 원문이 아니다
    started: float
    policy: _AuditPolicy
    stage: str
    handle: object | None = None
    begun: bool = False
    begin_failed: bool = False

    def begin(self) -> None:
        auditor = self.policy.call_audit
        if auditor is None:
            return
        try:
            # 훅이 값을 고쳐도 키트 행(`fallback`)에 번지지 않게 사본을 넘긴다.
            handle = auditor.begin(self.entry, self.context, copy.deepcopy(self.view), self.stage)
        except Exception as failure:
            self.begin_failed = True
            _hook_failed("begin", failure)
        else:
            self.handle = handle
            self.begun = True

    def end(self, outcome: str, code: str | None, *, kit_row: bool = True) -> None:
        """호출의 끝. `kit_row=False`(스코프 거부)는 키트 감사 행을 만들지 않는다 — 보안 기록만."""
        auditor = self.policy.call_audit
        if auditor is None:
            if kit_row:
                self.fallback(outcome, code)
            return
        if not self.begun:  # `begin` 이 실패한 호출 — `finish` 짝이 없다
            return
        try:
            auditor.finish(self.handle, self.context, outcome, code)
        except (
            Exception
        ) as failure:  # 응답은 그대로 — 대신 키트 감사 행이 남아 호출이 빠지지 않는다
            _hook_failed("finish", failure)
            if kit_row:
                self.fallback(outcome, code, hook="finish_failed")

    def fallback(self, outcome: str, code: str | None, *, hook: str | None = None) -> None:
        """키트 감사 행(`mcp.tool.called`). 대체 훅이 실패했을 때 `hook` 에 까닭을 남긴다."""
        _audit(self.entry, self.view, outcome, self.started, code, self.policy, hook=hook)


def _audit(
    entry: Tool,
    view: Mapping[str, object],
    outcome: str,
    started: float,
    code: str | None,
    policy: _AuditPolicy,
    *,
    hook: str | None = None,
) -> None:
    """도구 호출 감사 1건 — 업무 트랜잭션 밖이라 도구가 실패해도 남는다. `view` 는 이미 제한을 거친
    인자(검사에 떨어진 호출은 값이 전부 `***`). 읽기 도구의 성공 호출만 `MCP["AUDIT_READ_TOOLS"]` 로
    줄인다(실패·인자 거부와, 대체 훅 실패로 남기는 행은 늘 남긴다)."""
    # 훅 실패로 대신 남기는 행(`hook`)은 샘플링하지 않는다 — 빠지면 호출이 어디에도 안 남는다.
    if hook is None and outcome == "ok" and entry.read_only and not conf.sampled(policy.read_ratio):
        return
    meta: dict[str, object] = {
        "tool": entry.name,
        "args": dict(view),
        "outcome": outcome,
        "ms": int((time.monotonic() - started) * 1000),
    }
    if code is not None:
        meta["error"] = code
    if hook is not None:
        meta["call_audit"] = hook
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
