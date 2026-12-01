"""인증 신호.

`password_changed` — 비밀번호가 바뀌었다(재설정·변경). 인자 `user`.
`revoke_refresh_families` 가 받아 그 사용자의 살아 있는 리프레시 패밀리를 폐기한다.
"""

from django.contrib.auth.base_user import AbstractBaseUser
from django.dispatch import Signal

password_changed = Signal()


def revoke_refresh_families(user: AbstractBaseUser, **_: object) -> None:
    """그 사용자의 살아 있는 리프레시 패밀리를 모두 폐기하고 감사에 한 건 남긴다."""
    from sandcorp_kit.audit.record import record_change
    from sandcorp_kit.auth.models import RefreshTokenFamily
    from sandcorp_kit.core.clock import now

    count = RefreshTokenFamily.objects.filter(user_id=user.pk, revoked_at__isnull=True).update(
        revoked_at=now(), revoke_reason="password_changed"
    )
    if count:
        record_change(
            "auth.refresh.revoked",
            target_type="user",
            target_id=user.pk,
            changes={},
            meta={"reason": "password_changed", "families": count},
        )
