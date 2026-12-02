"""Streamable HTTP 전송 — 한 엔드포인트(spec/modules/mcp.md 「전송」).

POST 한 번 → JSON 한 답(SSE 없음, 세션 ID 없음). 검사 순서:
메서드(405) → `Origin`(403) → 본문 크기(413) → `MCP-Protocol-Version`(400) → Bearer·`aud`(401)
→ JSON(400) → 배치 규칙(400) → 메시지 처리(200·202·403).
`endpoint`(동기)와 `async_endpoint`(ASGI)는 같은 본체(`_serve`)를 쓴다.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import cast

from asgiref.sync import sync_to_async
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.csrf import csrf_exempt

from sandcorp_kit.audit.context import AuditContext, current_audit_context, enter
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.conf import bearer_applies
from sandcorp_kit.auth.middleware import bearer_token
from sandcorp_kit.auth.resource import (
    ACCESS_TOKEN_ATTR,
    notify_bearer_rejected,
    reject,
    www_authenticate,
)
from sandcorp_kit.auth.tokens import AccessToken
from sandcorp_kit.core.clock import clock
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import (
    KitError,
    TenantForbidden,
    error_response,
    http_answer,
    http_config_answer,
)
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


def _why_unauthenticated(request: HttpRequest) -> str:
    """검증된 토큰이 요청에 없다 — 토큰이 없었나, 보호 경로 밖이라 읽히지 않았나, 미들웨어가
    없나. (Bearer 가 있고 검증이 실패했으면 `BearerMiddleware` 가 이미 401 로 끝냈다.)"""
    if bearer_token(request) is None:
        return "missing"
    return "outside_protected_paths" if not bearer_applies(request.path) else "unverified"


def _resolved(
    resolver: Callable[[HttpRequest], Principal], request: HttpRequest
) -> Principal | HttpResponse:
    """`MCP["PRINCIPAL_RESOLVER"]` 가 주체를 정한다 — 토큰 읽기·`aud` 검사·`current_principal` 은
    건너뛴다. 인증은 해석기 앞에서 앱이 끝냈다고 본다. 주체가 아닌 값을 주거나 예외를 던지면
    키트 Bearer 경로로 되돌아가지 않고 닫는다(500 `internal_error`, 내용 없음).

    테넌트는 키트가 대조한다: 주체에 `tenant_id` 가 있는데 요청 테넌트 문맥이 없거나 다르면
    닫는다(403 `tenant_forbidden` + 보안 기록 — Bearer 경로가 남의 테넌트 멤버를 거부하는 것과
    같다). 주체에 `tenant_id` 가 없으면 대조할 값이 없어 통과한다."""
    try:
        principal = resolver(request)
    except KitError as failure:
        return failure.response()
    except ImproperlyConfigured as failure:
        return http_config_answer(request, failure)
    except Exception as failure:
        # 예외 문장은 남기지 않는다(요청의 자격 증명이 섞일 수 있다) — 클래스 이름만
        return http_config_answer(
            request, ImproperlyConfigured(f"MCP 주체 해석기가 {type(failure).__name__} 로 실패했다")
        )
    if not isinstance(principal, Principal):
        return http_config_answer(
            request,
            ImproperlyConfigured(
                f"MCP 주체 해석기가 Principal 이 아닌 {type(principal).__name__} 을 돌려줬다"
            ),
        )
    if principal.tenant_id is not None:
        tenant = current_tenant_or_none()
        if tenant is None or tenant.pk != principal.tenant_id:
            return http_answer(request, TenantForbidden("주체의 테넌트가 요청 테넌트와 다르다"))
    return replace(principal, via="mcp")


def _principal(request: HttpRequest) -> tuple[Principal | HttpResponse, AccessToken | None]:
    """요청의 주체(또는 거부 응답)와 `ToolContext.access`. 해석기가 있으면 토큰을 읽지 않는다."""
    try:
        resolver = conf.principal_resolver()
    except ImproperlyConfigured as failure:
        return http_config_answer(request, failure), None
    if resolver is not None:
        return _resolved(resolver, request), None
    access = cast(AccessToken | None, getattr(request, ACCESS_TOKEN_ATTR, None))
    if access is None:
        notify_bearer_rejected(request, _why_unauthenticated(request))
        return _unauthorized(), None
    resource = conf.resource()
    if access.claims.get("aud") != resource:  # 다른 자원용 토큰(토큰 전달 금지)
        notify_bearer_rejected(request, "audience")
        return reject("audience", resource).response(), None
    from sandcorp_kit.perm.check import current_principal

    try:
        principal = current_principal(request)
    except KitError as failure:
        return failure.response(), None
    return replace(principal, via="mcp"), access


def _version(request: HttpRequest) -> str | None:
    value = request.headers.get(VERSION_HEADER) or ASSUMED_VERSION
    return value if value in SUPPORTED_VERSIONS else None


def _serve(request: HttpRequest) -> HttpResponse:
    """엔드포인트 본체 — `endpoint`·`async_endpoint` 가 둘 다 이것 하나를 부른다. 앞단 검사·
    주체 해석·목록 정책·확인·감사·인자 제한·배치가 두 입구에서 같은 코드라 규칙이 갈릴 수 없다."""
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
    principal, access = _principal(request)
    if isinstance(principal, HttpResponse):
        return principal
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


@csrf_exempt
def endpoint(request: HttpRequest) -> HttpResponse:
    return _serve(request)


@csrf_exempt
@transaction.non_atomic_requests
async def async_endpoint(request: HttpRequest) -> HttpResponse:
    """ASGI 용 async 뷰. 키트의 동기 부분(DB 접근 — 감사 저장·보안 기록·테넌트 문맥 — 과 동기 훅인
    주체 해석기·`CALL_AUDIT`)은 `sync_to_async(thread_sensitive=True)` 한 곳에서 돌려 Django 가
    그 스레드의 DB 연결을 요청 뒤 닫게 한다(키트가 스레드·연결을 따로 열지 않는다). 코루틴
    처리기는 요청의 이벤트 루프에서 기다린다(`protocol._settle`).

    `non_atomic_requests` — Django 는 async 뷰를 `ATOMIC_REQUESTS` 로 감쌀 수 없어(`RuntimeError`)
    이것이 없으면 그 설정의 앱에서 모든 요청이 500 이다. 키트는 도구를 트랜잭션으로 감싸지
    않는다(도구가 필요하면 스스로 `atomic`). 동기 `endpoint` 는 `ATOMIC_REQUESTS` 가
    요청을 감싼다."""
    return await sync_to_async(_serve, thread_sensitive=True)(request)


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


def mcp_urls(route: str = "mcp", *, asynchronous: bool = False) -> list[URLPattern]:
    """`path("", include(mcp_urls()))` — 기본 `/mcp`. ASGI 로 서비스하고 처리기가 코루틴이면
    `asynchronous=True`(같은 규칙의 `async_endpoint`)."""
    if asynchronous:
        return [path(route, async_endpoint, name="kit-mcp-async")]
    return [path(route, endpoint, name="kit-mcp")]
