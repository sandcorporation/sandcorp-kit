from django.apps import AppConfig


class AiConfig(AppConfig):
    name = "sandcorp_kit.ai"
    label = "kit_ai"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.ai import checks  # noqa: F401 — 시스템 점검 등록

        # 앱마다 `prompts.py`(기본 판)·`actions.py`(`@action`)를 읽는다
        autodiscover_modules("prompts", "actions")
