"""데모 구독 — 명단 가져오기 완료 사건 → 구독자 `follow_up` → 후속 처리기가 메일(배달 밖).

구독자 안에서 바로 메일을 보내면 `SubscriberSideEffect` 로 그 행만 `dead`, 메일 0.
"""

import pytest
from booking.followups import SUMMARY_TO
from booking.subscribers import IMPORT_SUMMARY
from django.core import mail
from django.core.mail import send_mail

from sandcorp_kit.core import events, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.events import EventEnvelope, emit, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, ProcessedEvent, Tenant

NAME = "sheets.import.committed"


@pytest.fixture
def academy(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def test_import_committed_queues_summary_mail_outside_delivery(academy: Tenant) -> None:
    with with_tenant(academy):
        envelope = emit(NAME, payload={"job": 7})
    worker.run_once("w1")  # 배달 — 구독자는 후속 행만 낸다
    assert mail.outbox == []
    follow = Outbox.objects.get(topic=IMPORT_SUMMARY)
    key = envelope.key("demo.import_summary")
    assert follow.idempotency_key == f"demo.import_summary:{key}:summary"
    assert ProcessedEvent.objects.filter(event_key=key).count() == 1
    worker.run_once("w1")  # 후속 처리기 — 배달 밖이라 메일이 나간다
    assert [m.to for m in mail.outbox] == [[SUMMARY_TO]]
    assert "7" in mail.outbox[0].body


def test_subscriber_sending_mail_directly_is_dead_without_mail(
    academy: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))

    @subscriber(NAME, group="demo.mail_directly")
    def mail_directly(envelope: EventEnvelope) -> None:
        send_mail("완료", "바로 보낸다", None, [SUMMARY_TO])

    with with_tenant(academy):
        emit(NAME, payload={"job": 8})
    worker.run_once("w1")
    row = Outbox.objects.get(topic=events.TOPIC)
    assert (row.status, "SubscriberSideEffect" in row.last_error) == ("dead", True)
    assert mail.outbox == []
    assert ProcessedEvent.objects.count() == 0
