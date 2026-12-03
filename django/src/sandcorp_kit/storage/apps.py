from django.apps import AppConfig


class StorageConfig(AppConfig):
    name = "sandcorp_kit.storage"
    label = "kit_storage"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.storage import (
            checks,  # noqa: F401 — 기동 검사 등록
            service,  # noqa: F401 — 사건 선언·전이표 등록
        )
