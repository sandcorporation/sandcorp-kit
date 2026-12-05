from django.apps import AppConfig


class UsageConfig(AppConfig):
    name = "sandcorp_kit.usage"
    label = "kit_usage"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.core import outbox
        from sandcorp_kit.usage import checks, errors, exporting, reservation  # noqa: F401 — 점검·오류 갈래·전이표

        outbox.register(exporting.TOPIC, exporting.ExportHandler())

        # 앱마다 `usage.py`(규칙 선언)를 읽는다 — 등록은 앱 적재 때(봉인 전).
        autodiscover_modules("usage")
