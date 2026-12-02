"""`AuditMiddleware` — 요청마다 감사 문맥(`request_id`·IP·주체)을 연다.

`TenantMiddleware` **앞**에 둔다 — 테넌트 해석 거부(`tenant_mismatch`)도 이 문맥으로 기록한다.
"""

import re
from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from sandcorp_kit.audit.context import AuditContext, enter
from sandcorp_kit.audit.ip import client_ip, store
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.tenancy import request_principal

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def request_id_of(request: HttpRequest) -> str:
    """들어온 `X-Request-ID` 가 안전한 모양(영숫자·`._-`, 64자 이하)이면 그것, 아니면 새 ULID."""
    given = request.headers.get(REQUEST_ID_HEADER, "")
    return given if _REQUEST_ID.fullmatch(given) else new_ulid()


class AuditMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        ctx = AuditContext(
            request_id=request_id_of(request),
            # `X-Forwarded-For` 는 `TRUSTED_PROXIES` 가 있을 때만, 신뢰 프록시가 건넨 것만 읽는다.
            # 저장 형식(`IP_STORAGE`)은 여기서 한 번 적용한다 — 문맥의 `ip` 는 이미 줄어든 값.
            ip=store(client_ip(request)),
            principal_of=lambda: request_principal(request),
            anonymous_via="web",
        )
        with enter(ctx):
            response = self.get_response(request)
        response[REQUEST_ID_HEADER] = ctx.request_id
        return response
