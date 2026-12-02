from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "sandcorp_kit.core"
    label = "kit_core"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.core import (
            checks,  # noqa: F401 — 시스템 점검 등록
            events,  # noqa: F401 — `core.event` 처리기·재큐 훅 등록
            ops,  # noqa: F401 — 등록부(봉인 전에)
            outbox,  # noqa: F401 — 등록부(봉인 전에)
            transitions,  # noqa: F401 — 등록부(봉인 전에)
        )
        from sandcorp_kit.core.ext import bindings  # noqa: F401 — 기록 계정 등록부(봉인 전에)
        from sandcorp_kit.core.state import checks as state_checks  # noqa: F401 — 상태 백엔드 점검

        autodiscover_modules("slots")  # 앱의 `slots.py` Slot 선언(어댑터 모듈은 import 하지 않는다)
        autodiscover_modules("ops")  # 앱의 `ops.py` 운영 설정 선언을 모은다
        autodiscover_modules("subscribers")  # 앱의 `subscribers.py` 구독자를 모은다
