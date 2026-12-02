"""데모 앱 소유 확인 번호 — 학원 앱이 이미 가진 확인 체계(발급·재사용 방지·유효시간).

MCP 도구 `Tool(confirm="app")` 은 키트의 확인 토큰 엔진을 쓰지 않고 이 번호를 `ctx.confirm_token`
으로 받아 처리기 안에서 확인한다. 서명한 번호(사용자·예약 묶음, 5분)를 한 번만 받는다.
"""

from django.core.cache import cache
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner

from sandcorp_kit.core.errors import Rejected

_SIGNER = TimestampSigner(salt="booking.app_confirm")
TTL_SECONDS = 300


def issue(user_id: str, booking_id: int) -> str:
    return _SIGNER.sign(f"{user_id}:{booking_id}")


def redeem(code: str | None, user_id: str | None, booking_id: int) -> None:
    """맞고 처음 쓰는 번호만 통과한다. 아니면 `Rejected`(도구 오류 `invalid_confirm_code`)."""
    if code is None:
        raise Rejected("확인 번호가 필요하다", code="confirm_required")
    try:
        body = _SIGNER.unsign(code, max_age=TTL_SECONDS)
    except (BadSignature, SignatureExpired):
        raise Rejected("확인 번호가 올바르지 않다", code="invalid_confirm_code") from None
    if body != f"{user_id}:{booking_id}":
        raise Rejected("확인 번호가 올바르지 않다", code="invalid_confirm_code")
    if not cache.add(f"app-confirm:{code}", 1, TTL_SECONDS):  # 재사용 방지
        raise Rejected("이미 쓴 확인 번호다", code="invalid_confirm_code")
