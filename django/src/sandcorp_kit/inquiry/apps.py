from django.apps import AppConfig


class InquiryConfig(AppConfig):
    name = "sandcorp_kit.inquiry"
    label = "kit_inquiry"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.inquiry import checks, states  # noqa: F401 — 점검·전이표 적재가 등록
