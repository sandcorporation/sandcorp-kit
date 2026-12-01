"""인증 신호.

`password_changed` — 비밀번호가 바뀌었다(재설정·변경). 인자 `user`.
`revoke_refresh_families` 가 받아 그 사용자의 살아 있는 리프레시 패밀리를 폐기한다.

키트 밖의 길(Django `SetPasswordForm`·admin 비밀번호 폼·`changepassword`·
`user.set_password()` 뒤 `save()`·`set_unusable_password()`)도 같은 폐기를 거치게 사용자 모델
저장을 본다: `pre_save` 가 저장된 해시와 비교해 표시하고 `post_save` 가 폐기한다.
`QuerySet.update(password=…)` 는 신호가 없어 잡지 못한다.
"""

from django.contrib.auth.base_user import AbstractBaseUser
from django.dispatch import Signal

password_changed = Signal()

_CHANGED = "_kit_password_changed"


def mark_password_change(
    sender: type[AbstractBaseUser],
    instance: AbstractBaseUser,
    raw: bool = False,
    update_fields: frozenset[str] | None = None,
    **_: object,
) -> None:
    """사용자 저장 전: 비밀번호 해시가 저장된 것과 다르면 표시한다."""
    setattr(instance, _CHANGED, False)
    if raw or instance._state.adding or instance.pk is None:
        return
    if update_fields is not None and "password" not in update_fields:
        return
    if "password" not in instance.__dict__:  # 미룬 필드 — 바꾸지 않았다
        return
    stored = (
        sender._default_manager.using(instance._state.db or "default")
        .filter(pk=instance.pk)
        .values_list("password", flat=True)
        .first()
    )
    setattr(instance, _CHANGED, stored is not None and stored != instance.password)


def revoke_on_password_save(instance: AbstractBaseUser, **_: object) -> None:
    """사용자 저장 뒤: 해시가 바뀌었으면 리프레시 패밀리를 폐기한다."""
    if getattr(instance, _CHANGED, False):
        setattr(instance, _CHANGED, False)
        revoke_refresh_families(instance)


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
