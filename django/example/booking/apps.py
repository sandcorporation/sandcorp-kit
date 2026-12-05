from django.apps import AppConfig


class BookingConfig(AppConfig):
    name = "booking"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        import policies  # noqa: F401 — 정산 수수료 규칙 등록

        from booking import (  # noqa: F401 — 객체 규칙·예약 이벤트·후속 처리기·주문 해석기 등록
            attachments,
            automation,
            followups,
            inquiries,
            payments,
            retention,
            rules,
        )
        from booking.models import Booking, Inquiry, Student
        from sandcorp_kit.ai.slots import llm_provider
        from sandcorp_kit.audit.tracking import track

        # 데모의 fake AI — 검색 문장을 목록 조건으로 바꾼다(키트 FakeProvider 는 되돌리기만 한다).
        llm_provider.adapters.register("fake", "booking.demo_ai.DemoFakeProvider", replace=True)
        track(
            Booking, fields=["course", "student", "status", "memo", "starts_at", "tag", "absent_at"]
        )
        attachments.register_purpose()
        retention.register_policy()
        track(Inquiry, fields=["status", "reply", "answered_at"])
        # 문의함 파기 연결 — 사본(`AiRun`·`Proposal`)을 만드는 `inquiries.draft_kit_reply` 와 한 쌍.
        from sandcorp_kit.inquiry.retention import LINKS

        if "booking.kit_copies" not in LINKS:  # 앱 적재가 시험 안에서 다시 돌아도 한 번만
            LINKS.register("booking.kit_copies", inquiries.kit_copies)
        track(Student, fields=["name", "phone", "email", "course", "access_code_hash"])
