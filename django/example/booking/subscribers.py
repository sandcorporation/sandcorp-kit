"""데모 구독자 — `kit_core` 가 앱마다 `subscribers.py` 를 찾아 등록한다.

구독자는 DB 쓰기와 `follow_up` 만 한다. 메일은 후속 Outbox 처리기(`booking.followups`)가
배달 밖에서 보낸다 — 구독자 안에서 바로 보내면 `SubscriberSideEffect`.
"""

from sandcorp_kit.core.events import EventEnvelope, follow_up, subscriber

IMPORT_SUMMARY = "demo.import_summary"


@subscriber("sheets.import.committed", group="demo.import_summary")
def queue_import_summary(envelope: EventEnvelope) -> None:
    follow_up(IMPORT_SUMMARY, {"job": envelope.payload.get("job")}, name="summary")
