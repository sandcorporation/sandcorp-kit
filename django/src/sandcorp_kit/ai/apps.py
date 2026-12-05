from django.apps import AppConfig


class AiConfig(AppConfig):
    name = "sandcorp_kit.ai"
    label = "kit_ai"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.ai import actions, checks, rules  # noqa: F401 — 점검·등록부

        rules.register_defaults()  # 기본 조건 연산자(봉인 전에)

        # 시한이 지나 예약액으로 확정된 사용량 예약의 `AiRun` 을 닫는다(`usage.expire` 의 신호)
        from sandcorp_kit.ai import budget
        from sandcorp_kit.usage.signals import reservation_expired

        reservation_expired.connect(budget.expire_run, dispatch_uid="kit_ai.expire_run", weak=False)

        # 앱마다 `prompts.py`(기본 판)·`actions.py`(`@action`)를 읽는다
        autodiscover_modules("prompts", "actions")
