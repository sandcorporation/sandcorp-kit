from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "sandcorp_kit.core"
    label = "kit_core"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.core import checks  # noqa: F401 — 시스템 점검 등록
