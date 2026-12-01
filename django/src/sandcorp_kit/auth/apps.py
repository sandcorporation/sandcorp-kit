from django.apps import AppConfig


class AuthConfig(AppConfig):
    name = "sandcorp_kit.auth"
    label = "kit_auth"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.auth import checks  # noqa: F401 — 시스템 검사 등록
        from sandcorp_kit.auth.issuer import install
        from sandcorp_kit.auth.signals import password_changed, revoke_refresh_families

        password_changed.connect(revoke_refresh_families, dispatch_uid="kit_auth.revoke_refresh")

        install()
