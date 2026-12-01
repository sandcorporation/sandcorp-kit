from django.apps import AppConfig


class SheetsConfig(AppConfig):
    name = "sandcorp_kit.sheets"
    label = "kit_sheets"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.utils.module_loading import autodiscover_modules

        autodiscover_modules("sheets")  # 앱마다 `sheets.py` 의 `register(SheetSpec)` 를 읽는다
