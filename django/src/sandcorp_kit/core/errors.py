"""오류 형식(spec/modules/core.md 「오류 형식」).

본문은 언제나 `{"error": "<code>", "message": "<사람용>", "fields": {"<필드>": ["<code>"]}}` 이고,
오류에 따라 키를 더한다(예: 501 `feature_unavailable` 의 `module`).
"""

from collections.abc import Mapping, Sequence
from typing import ClassVar

from django.http import JsonResponse

FieldErrors = Mapping[str, Sequence[str]]


class KitError(Exception):
    """오류 형식으로 답할 수 있는 키트 오류. `process_exception` 이 응답으로 바꾼다."""

    code = "error"
    status = 400
    # 참이면 이 오류로 끝난 요청을 보안 기록(`SecurityEvent`, 감사 모듈)에 남긴다.
    security: ClassVar[bool] = False

    def __init__(
        self,
        message: str = "",
        *,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.fields: dict[str, list[str]] = {k: list(v) for k, v in (fields or {}).items()}
        self.extra: dict[str, str] = dict(extra or {})

    def response(self) -> JsonResponse:
        return error_response(
            self.code, str(self), self.status, fields=self.fields, extra=self.extra
        )


def error_body(
    code: str,
    message: str,
    *,
    fields: FieldErrors | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "error": code,
        "message": message,
        "fields": {k: list(v) for k, v in (fields or {}).items()},
    }
    for key, value in (extra or {}).items():
        if key in body:
            raise ValueError(f"오류 형식의 고정 키는 덮어쓸 수 없다: {key}")
        body[key] = value
    return body


def error_response(
    code: str,
    message: str,
    status: int,
    *,
    fields: FieldErrors | None = None,
    extra: Mapping[str, str] | None = None,
) -> JsonResponse:
    return JsonResponse(
        error_body(code, message, fields=fields, extra=extra),
        status=status,
        json_dumps_params={"ensure_ascii": False},
    )


class Unauthenticated(KitError):
    code = "unauthenticated"
    status = 401


class InsufficientScope(KitError):
    """주체에게 그 동작의 스코프가 없다. 보안 기록에 남는다."""

    code = "insufficient_scope"
    status = 403
    security = True


class NotFound(KitError):
    """없는 행. 다른 테넌트의 행도 이것이다(존재를 드러내지 않는다)."""

    code = "not_found"
    status = 404


class InvalidArgs(KitError):
    code = "invalid_args"
    status = 400


class InvalidFilter(KitError):
    """목록 쿼리가 허용 목록 밖이거나 읽을 수 없는 필드를 썼거나 값이 틀렸다."""

    code = "invalid_filter"
    status = 400


class InvalidCursor(KitError):
    """keyset `cursor` 가 위조됐거나 다른 목록 쿼리의 것이다."""

    code = "invalid_cursor"
    status = 400


class FeatureUnavailable(KitError):
    """선택 모듈이 없어 못 하는 기능. 본문에 `module` 을 더한다."""

    code = "feature_unavailable"
    status = 501

    def __init__(self, module: str, message: str = "") -> None:
        super().__init__(message or f"{module} 모듈이 설치되지 않았다", extra={"module": module})


class TenantError(KitError):
    code = "tenant_error"
    status = 400


class NoTenantContext(TenantError):
    """다중 테넌트에서 문맥 없이 테넌트 행을 읽거나 쓰려 했다."""

    code = "tenant_required"
    status = 400


class CrossTenantReference(TenantError):
    """다른 테넌트의 행을 가리키는 FK·테넌트 값을 쓰려 했다."""

    code = "cross_tenant_reference"
    status = 400


class TenantMismatch(TenantError):
    """테넌트 후보(토큰·헤더·서브도메인)가 서로 다르다."""

    code = "tenant_mismatch"
    status = 400
    security = True


class TenantForbidden(TenantError):
    """없는·정지된 테넌트이거나 세션 사용자의 활성 멤버십이 없다."""

    code = "tenant_forbidden"
    status = 403
    security = True
