"""`UsageGuardMiddleware` — 경로 표(`USAGE["HTTP"]["ROUTES"]`)에 있는 경로의 요청 수 한도
(spec/modules/usage.md 「HTTP 미들웨어」).

`TenantMiddleware`(테넌트 문맥)와 인증(`BearerMiddleware`·`ScopeMiddleware`) **뒤**에 둔다 — 주체와
테넌트를 알아야 센다. 경로 접두어에 맞으면 그 `call_type` 의 `entry=http` 요청 수 규칙을 한 번
올리고(맞는 카운터가 여럿이면 한 `atomic` — 통째 롤백), 넘으면 429 + `Retry-After` 로 답하며 뷰를
부르지 않는다. IP 는 감사 모듈의 신뢰 프록시 규칙(`AUDIT["TRUSTED_PROXIES"]`)으로만 얻는다 — 날
`X-Forwarded-For` 를 읽지 않는다. 이 미들웨어는 권한 검사보다 앞이라 권한 없는 요청도 센다(방어선의
몫 — 권한 뒤에서만 세려면 `@usage_limited`).
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from sandcorp_kit.core.errors import KitError, http_answer
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.usage import counters, routes
from sandcorp_kit.usage.rules import ENTRY_HTTP


class UsageGuardMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        route = routes.match(request.path_info)
        if route is None:
            return self.get_response(request)
        try:
            counters.consume(
                ENTRY_HTTP,
                route.call_type,
                subject=routes.subject_of(request_principal(request)),
                keys=routes.key_values(route, request),
            )
        except KitError as error:
            return http_answer(request, error)
        return self.get_response(request)
