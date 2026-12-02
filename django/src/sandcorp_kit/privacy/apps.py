from django.apps import AppConfig


class PrivacyConfig(AppConfig):
    name = "sandcorp_kit.privacy"
    label = "kit_privacy"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.core.fields import install_pii_policy
        from sandcorp_kit.core.readiness import register_readiness
        from sandcorp_kit.privacy import checks, keys, policy, reveal, slots  # noqa: F401 — 점검·사건·Slot

        # 앱 적재가 시험 안에서 다시 돌아도 같은 정책·검사를 다시 설치할 뿐이다(멱등).
        install_pii_policy(policy.POLICY)
        register_readiness("privacy", keys.readiness)
