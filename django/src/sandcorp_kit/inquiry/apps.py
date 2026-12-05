from django.apps import AppConfig


class InquiryConfig(AppConfig):
    name = "sandcorp_kit.inquiry"
    label = "kit_inquiry"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from sandcorp_kit.inquiry import (  # noqa: F401 — 점검·사건 선언·전이표·admin 등록
            admin,
            checks,
            events,
            retention,
            states,
        )

        # 보관 정책 — 앱 적재가 시험 안에서 다시 돌아도 같은 이름을 덮어쓸 뿐이다(멱등).
        retention.register_policy()
