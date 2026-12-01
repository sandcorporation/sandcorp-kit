"""테넌트 경계 오류. `code` 는 오류 형식(`{"error": code}`)의 값이다."""


class TenantError(Exception):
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


class TenantForbidden(TenantError):
    """없는·정지된 테넌트이거나 세션 사용자의 활성 멤버십이 없다."""

    code = "tenant_forbidden"
    status = 403
