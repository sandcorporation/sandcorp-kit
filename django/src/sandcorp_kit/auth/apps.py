from django.apps import AppConfig


class AuthConfig(AppConfig):
    name = "sandcorp_kit.auth"
    label = "kit_auth"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.conf import settings
        from django.db.models.signals import post_save, pre_save

        from sandcorp_kit.auth import checks  # noqa: F401 — 시스템 검사 등록
        from sandcorp_kit.auth.issuer import install
        from sandcorp_kit.auth.resource import outside_scope_name
        from sandcorp_kit.auth.signals import (
            mark_password_change,
            password_changed,
            revoke_on_password_save,
            revoke_refresh_families,
        )
        from sandcorp_kit.core.errors import register_scope_namer

        password_changed.connect(revoke_refresh_families, dispatch_uid="kit_auth.revoke_refresh")
        # 키트 밖 비밀번호 변경 길(SetPasswordForm·admin·changepassword·set_password+save).
        user_model = settings.AUTH_USER_MODEL
        pre_save.connect(mark_password_change, sender=user_model, dispatch_uid="kit_auth.pw_mark")
        post_save.connect(
            revoke_on_password_save, sender=user_model, dispatch_uid="kit_auth.pw_revoke"
        )

        install()
        register_scope_namer(outside_scope_name)
