from django.apps import AppConfig


class AiConfig(AppConfig):
    name = "sandcorp_kit.ai"
    label = "kit_ai"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.ai import checks  # noqa: F401 — 시스템 점검 등록

        autodiscover_modules("prompts")  # 앱마다 `prompts.py` 의 `default_prompt(...)` 를 읽는다
