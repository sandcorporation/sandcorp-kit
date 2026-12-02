"""Streamable HTTP 전송 — 한 엔드포인트(spec/modules/mcp.md 「전송」).

POST 한 번 → JSON 한 답(SSE 없음, 세션 ID 없음). 검사 순서:
메서드(405) → `Origin`(403) → 본문 크기(413) → `MCP-Protocol-Version`(400) → Bearer·`aud`(401)
→ JSON(400) → 배치 규칙(400) → 메시지 처리(200·202·403).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import cast

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt

from sandcorp_kit.audit.context import AuditContext, current_audit_context, enter
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR, reject, www_authenticate
from sandcorp_kit.auth.tokens import AccessToken
from sandcorp_kit.core.clock import clock
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import KitError, error_response
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mcp import conf
from sandcorp_kit.mcp.protocol import (
    ASSUMED_VERSION,
    BATCH_VERSIONS,
    INVALID_REQUEST,
    PARSE_ERROR,
    SUPPORTED_VERSIONS,
    Message,
    ScopeChallenge,
    Session,
    error,
    handle,
    kind_of,
)
from sandcorp_kit.mcp.registry import ToolContext

VERSION_HEADER = "MCP-Protocol-Version"


def _json(body: object, status: int = 200) -> JsonResponse:
    return JsonResponse(body, status=status, safe=False, json_dumps_params={"ensure_ascii": False})


def _bad_request(text: str, code: int = INVALID_REQUEST) -> JsonResponse:
    return _json(error(None, code, text), 400)


def _unauthorized() -> HttpResponse:
    """토큰 없이 왔다 — 401 과 보호 자원 메타데이터 주소(클라이언트가 인가 서버를 찾는다)."""
    response = error_response("unauthenticated", "Bearer 토큰이 필요하다", 401)
    response["WWW-Authenticate"] = www_authenticate(conf.resource())
    return response


def _principal(request: HttpRequest) -> Principal | HttpResponse:
    access = cast(AccessToken | None, getattr(request, ACCESS_TOKEN_ATTR, None))
    if access is None:
        return _unauthorized()
    resource = conf.resource()
    if access.claims.get("aud") != resource:  # 다른 자원용 토큰(토큰 전달 금지)
        return reject("audience", resource).response()
    from sandcorp_kit.perm.check import current_principal

    try:
        principal = current_principal(request)
    except KitError as failure:
        return failure.response()
    return replace(principal, via="mcp")


def _version(request: HttpRequest) -> str | None:
    value = request.headers.get(VERSION_HEADER) or ASSUMED_VERSION
    return value if value in SUPPORTED_VERSIONS else None


@csrf_exempt
def endpoint(request: HttpRequest) -> HttpResponse:
    if request.method != "POST":
        response = HttpResponse(status=405)
        response["Allow"] = "POST"
        return response
    origin = request.headers.get("Origin")
    if origin is not None and origin not in conf.allowed_origins():
        record_security("mcp.origin", "origin", meta={"origin": origin[:200]})
        return error_response("origin_forbidden", "허용되지 않은 Origin", 403)
    length = request.META.get("CONTENT_LENGTH") or "0"
    if (length.isdecimal() and int(length) > conf.MAX_BODY) or len(request.body) > conf.MAX_BODY:
        return HttpResponse(status=413)
    version = _version(request)
    if version is None:
        return _bad_request(f"Unsupported {VERSION_HEADER}")
    principal = _principal(request)
    if isinstance(principal, HttpResponse):
        return principal
    access = cast(AccessToken | None, getattr(request, ACCESS_TOKEN_ATTR, None))
    try:
        payload: object = json.loads(request.body)
    except ValueError:
        return _bad_request("Parse error", PARSE_ERROR)
    session = Session(
        ToolContext(
            principal=principal,
            tenant=current_tenant_or_none(),
            clock=clock(),
            request_id="" if (ctx := current_audit_context()) is None else ctx.request_id,
            access=access,
            request=request,
        ),
        version,
    )
    with _audit_as(principal):
        if isinstance(payload, list):
            return _batch(payload, session)
        return _single(payload, session)


def _single(payload: object, session: Session) -> HttpResponse:
    kind = kind_of(payload)
    if kind == "invalid":
        return _bad_request("Invalid Request")
    if kind != "request":
        return HttpResponse(status=202)
    try:
        response = handle(cast(Message, payload), session)
    except ScopeChallenge as challenge:
        answer = _json(challenge.response, 403)
        answer["WWW-Authenticate"] = (
            f'Bearer error="insufficient_scope", scope="{challenge.scope}", '
            + www_authenticate(conf.resource()).removeprefix("Bearer ")
        )
        return answer
    return _json(response)


def _batch(payload: list[object], session: Session) -> HttpResponse:
    if session.version not in BATCH_VERSIONS:
        return _bad_request(f"JSON-RPC batch is not supported in {session.version}")
    if not payload:
        return _bad_request("Empty batch")
    for item in payload:
        if kind_of(item) == "request" and cast(Message, item)["method"] == "initialize":
            return _bad_request("initialize cannot be batched")
    responses: list[Message] = []
    for item in payload:
        try:
            response = handle(cast(Message, item), session)
        except ScopeChallenge as challenge:
            response = challenge.response
        if response is not None:
            responses.append(response)
    if not responses:
        return HttpResponse(status=202)
    return _json(responses)


@contextmanager
def _audit_as(principal: Principal) -> Iterator[None]:
    """도구 감사·보안 기록의 행위자를 `via=mcp` 주체로."""
    outer = current_audit_context()
    ctx = AuditContext(
        request_id="" if outer is None else outer.request_id,
        ip="" if outer is None else outer.ip,
        principal_of=lambda: principal,
        security_seen=set() if outer is None else outer.security_seen,
    )
    with enter(ctx):
        yield


def mcp_urls(route: str = "mcp") -> list[URLPattern]:
    """`path("", include(mcp_urls()))` — 기본 `/mcp`."""
    return [path(route, endpoint, name="kit-mcp")]
