from django.apps import AppConfig


class InquiryConfig(AppConfig):
    name = "sandcorp_kit.inquiry"
    label = "kit_inquiry"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.inquiry import checks, events, states  # noqa: F401 — 점검·사건 선언·전이표
