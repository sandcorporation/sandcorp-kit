"""공개 데모 오류 — 오류 형식(`{error, message, fields}`)을 따른다."""

from sandcorp_kit.core.errors import NotPermitted, Transient
from sandcorp_kit.inquiry.errors import RateLimited as KitRateLimited


class DemoDisabled(NotPermitted):
    """공개 데모에서 끈 입구(가입·비밀번호·클라이언트 등록 등)."""

    code = "demo_disabled"
    status = 403


class RateLimited(KitRateLimited):
    """IP 한도 초과. `Retry-After` 초. code·상태는 키트(`rate_limited` 429)의 것을 그대로 쓴다 —
    한 code 를 두 클래스가 선언하면 `kit_core.E101` 이다."""


class DemoFull(Transient):
    """체험 공간(임시 테넌트)이 가득 찼다."""

    code = "demo_full"
    status = 503
