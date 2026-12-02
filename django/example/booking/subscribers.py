"""데모 구독자 — `kit_core` 가 앱마다 `subscribers.py` 를 찾아 등록한다.

구독자는 DB 쓰기와 `follow_up` 만 한다. 메일은 후속 Outbox 처리기(`booking.followups`)가
배달 밖에서 보낸다 — 구독자 안에서 바로 보내면 `SubscriberSideEffect`.
"""

from booking import payments
from sandcorp_kit.core.events import EventEnvelope, follow_up, subscriber

IMPORT_SUMMARY = "demo.import_summary"


@subscriber("sheets.import.committed", group="demo.import_summary")
def queue_import_summary(envelope: EventEnvelope) -> None:
    follow_up(IMPORT_SUMMARY, {"job": envelope.payload.get("job")}, name="summary")


@subscriber("payments.payment.paid", group="demo.booking_paid")
def confirm_booking_when_paid(envelope: EventEnvelope) -> None:
    """결제 승인 → 예약 확정(확정 메일은 알림 큐에 쌓기만 한다). 다시 배달돼도 한 번만 확정된다."""
    order_ref = envelope.payload.get("order_ref")
    if isinstance(order_ref, str):
        payments.confirm_paid(order_ref)
