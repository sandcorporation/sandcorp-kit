from django.apps import AppConfig


class SheetsConfig(AppConfig):
    name = "sandcorp_kit.sheets"
    label = "kit_sheets"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        from sandcorp_kit.sheets import (
            importing,  # noqa: F401 — 전이표 등록(`kit_jobs` 없이 HTTP 만 붙여도 봉인 전에)
            spec,  # noqa: F401 — 등록부
        )

        autodiscover_modules("sheets")  # 앱마다 `sheets.py` 의 `register(SheetSpec)` 를 읽는다
