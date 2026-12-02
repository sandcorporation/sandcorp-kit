"""공개 데모 오류 — 오류 형식(`{error, message, fields}`)을 따른다."""

from sandcorp_kit.core.errors import NotPermitted, Transient


class DemoDisabled(NotPermitted):
    """공개 데모에서 끈 입구(가입·비밀번호·클라이언트 등록 등)."""

    code = "demo_disabled"
    status = 403


class RateLimited(Transient):
    """IP 한도 초과. `Retry-After` 초."""

    code = "rate_limited"
    status = 429


class DemoFull(Transient):
    """체험 공간(임시 테넌트)이 가득 찼다."""

    code = "demo_full"
    status = 503
