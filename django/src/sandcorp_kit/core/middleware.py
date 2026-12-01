"""`TenantMiddleware` — 요청마다 테넌트 문맥을 열고 세션 주체를 붙인다.

`AuthenticationMiddleware` 뒤에 둔다. 거부와 뷰에서 난 `KitError` 는
오류 형식(`errors.error_response`)으로 답한다.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext

from django.http import HttpRequest, HttpResponse

from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import with_default_tenant, with_tenant
from sandcorp_kit.core.errors import KitError, TenantError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.signals import kit_error_answered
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
            with scope:
                set_request_principal(request, session_principal(request))
                return self.get_response(request)
        except TenantError as error:
            return answer(request, error)

    def process_exception(self, request: HttpRequest, exception: Exception) -> HttpResponse | None:
        """뷰에서 난 키트 오류(문맥 없음·교차 참조·목록 쿼리 등)를 오류 형식으로 바꾼다."""
        return answer(request, exception) if isinstance(exception, KitError) else None


def answer(request: HttpRequest, error: KitError) -> HttpResponse:
    """오류 형식 응답. 받는 쪽(감사)이 보안 기록을 남기도록 `kit_error_answered` 를 보낸다."""
    kit_error_answered.send(sender=type(error), request=request, error=error)
    return error.response()
