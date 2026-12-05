"""`TenantMiddleware` — 요청마다 테넌트 문맥·운영 설정 스냅숏(`ops_scope`)을 열고
세션 주체를 붙인다.

`AuthenticationMiddleware` 뒤에 둔다. 거부와 뷰에서 난 `KitError` 는
오류 형식(`errors.error_response`)으로 답한다.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse

from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import with_default_tenant, with_tenant
from sandcorp_kit.core.encfields import unreadable_scope
from sandcorp_kit.core.errors import (
    KitError,
    TenantError,
    http_answer,
    http_config_answer,
)
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import ops_scope
from sandcorp_kit.core.tenancy import resolve_tenant, session_principal, set_request_principal


class TenantMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        scope: AbstractContextManager[object]
        try:
            if tenancy() == "single":
                scope = with_default_tenant()
            else:
                tenant: Tenant | None = resolve_tenant(request)
                scope = nullcontext() if tenant is None else with_tenant(tenant)
            with scope, ops_scope(), unreadable_scope():
                set_request_principal(request, session_principal(request))
                return self.get_response(request)
        except KitError as error:
            if not isinstance(error, TenantError):
                raise
            return answer(request, error)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        """뷰에서 난 키트 오류(문맥 없음·교차 참조·목록 쿼리 등)를 오류 형식으로 바꾼다.

        설정 오류는 내용을 지운 500 `internal_error` + 운영 로그·알림. 고객 뷰의 `Http404`·
        `PermissionDenied` 는 Django 기본 처리에 남긴다."""
        if isinstance(exception, KitError):
            return answer(request, exception)
        if isinstance(exception, ImproperlyConfigured):  # 설정 오류(`is_config_error`)
            return http_config_answer(request, exception)
        return None


def answer(request: HttpRequest, error: KitError) -> HttpResponse:
    """오류 형식 응답 — `errors.http_answer`(상태·본문·머리, 신호 `kit_error_answered`)."""
    return http_answer(request, error)
