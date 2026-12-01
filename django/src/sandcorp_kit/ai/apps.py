from django.apps import AppConfig


class AiConfig(AppConfig):
    name = "sandcorp_kit.ai"
    label = "kit_ai"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.ai import actions, checks, rules  # noqa: F401 — 점검·등록부

        rules.register_defaults()  # 기본 조건 연산자(봉인 전에)

        # 앱마다 `prompts.py`(기본 판)·`actions.py`(`@action`)를 읽는다
        autodiscover_modules("prompts", "actions")
