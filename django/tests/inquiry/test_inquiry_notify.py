"""접수 알림 — 접수 사건 구독자가 직원에게 알림을 쌓는다(규약: spec/modules/inquiry.md 「알림」).

알림에는 개인정보가 없고, 알림이 실패해도 접수·사건은 그대로이며, 재전달에도 한 건이다.
"""

from __future__ import annotations

import json

import pytest
from django.conf import LazySettings
from django.test import Client

from sandcorp_kit.core import events, outbox, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected, Transient
from sandcorp_kit.core.models import Outbox, ProcessedEvent
from sandcorp_kit.inquiry import subscribers
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.service import Submission
from sandcorp_kit.notify import service as notify_service
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message, Template
from tests.inquiry.conftest import ALERT_TEMPLATE, QUIET, STAFF_TO
from tests.inquiry_helpers import (
    BODY,
    EMAIL,
    HANBIT,
    INPUT,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    inquiry_settings,
    received,
)

pytestmark = pytest.mark.django_db

ENTRY = Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY)
IP = "198.51.100.9"
ADMIN = "https://admin.example.test/inquiry/{id}"


@pytest.fixture
def alerts(settings: LazySettings, sites: Sites, mail: FakeChannel) -> FakeChannel:
    """알림을 켠다 — 받는 이 둘, 알림 템플릿, 관리 화면 주소."""
    notify = {"TEMPLATE": ALERT_TEMPLATE, "TO": list(STAFF_TO), "ADMIN_URL": ADMIN}
    settings.SANDCORP_KIT = inquiry_settings(limit=QUIET, NOTIFY=notify)
    return mail


def alerts_of(pk: str) -> list[Message]:
    found = Message.objects.filter(idempotency_key__startswith=f"inquiry.notify:{pk}:")
    return list(found.order_by("recipient"))


def event_rows() -> list[Outbox]:
    return list(Outbox.objects.filter(topic=events.TOPIC).order_by("pk"))


def drain() -> None:
    """사건 구독 → 알림 Message 의 발송까지 — 쌓인 일을 두 바퀴로 비운다."""
    worker.run_once("w")
    worker.run_once("w")


def test_one_alert_per_staff_address_without_any_personal_data(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    created = received(ENTRY, ip=IP)
    drain()
    found = alerts_of(created.pk)
    assert [m.recipient for m in found] == sorted(STAFF_TO)
    expected_vars = {
        "id": created.pk,
        "kind": "general",
        "received_at": created.received_at.isoformat(),
        "url": ADMIN.replace("{id}", created.pk),
    }
    for message in found:
        assert message.vars == expected_vars
        assert (message.related_type, message.related_id) == ("kit_inquiry.inquiry", created.pk)
    # 제목·본문·vars 어디에도 접수 필드가 없다 — 보낸 것(제목·본문)과 저장된 Message 모두
    assert sorted(s.recipient for s in alerts.sent) == sorted(STAFF_TO)
    for sent in alerts.sent:
        assert sent.subject == "새 문의(general)"
        assert created.pk in sent.body and ADMIN.replace("{id}", created.pk) in sent.body
    everything = json.dumps(
        [[s.subject, s.body, s.recipient] for s in alerts.sent]
        + [m.vars for m in found]
        + [[m.recipient, m.idempotency_key] for m in found],
        ensure_ascii=False,
    )
    assert not [p for p in PLAIN if p in everything]
    assert EMAIL not in everything and "hong" not in everything


def test_redelivery_of_the_event_still_gives_one_alert_per_address(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    created = received(ENTRY, ip=IP)
    drain()
    (row,) = [
        r for r in event_rows() if r.payload["envelope"]["name"] == "inquiry.inquiry.received"
    ]
    Outbox.objects.filter(pk=row.pk).update(status="dead")
    outbox.requeue(row.pk, actor="test")
    ProcessedEvent.objects.all().delete()  # 처리 기록마저 없어도 — 알림 키가 막는다
    drain()
    assert len(alerts_of(created.pk)) == len(STAFF_TO)
    assert len(alerts.sent) == len(STAFF_TO)
    # 알림 쌓기 자체를 다시 불러도 같은 Message
    again = [
        notify_service.send(
            ALERT_TEMPLATE,
            to=m.recipient,
            vars=m.vars,
            related=created,
            idempotency_key=m.idempotency_key,
        ).pk
        for m in alerts_of(created.pk)
    ]
    assert again == [m.pk for m in alerts_of(created.pk)]


def test_the_alert_key_is_stable_per_inquiry_and_address() -> None:
    one = subscribers.notify_key("A1", "desk@school.test")
    assert one == subscribers.notify_key("A1", "desk@school.test")
    assert one != subscribers.notify_key("A1", "boss@school.test")
    assert one != subscribers.notify_key("A2", "desk@school.test")
    assert "desk" not in one  # 주소를 키에 싣지 않는다


def test_channel_failure_fails_the_alert_message_only(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    alerts.fail = [Rejected("550 없는 주소"), Rejected("550 없는 주소")]
    created = received(ENTRY, ip=IP)
    drain()
    found = alerts_of(created.pk)
    assert [m.status for m in found] == ["failed", "failed"]
    # 접수 행·사건은 그대로, 구독 행은 알림을 쌓았으니 끝났다
    row = Inquiry.objects.get(pk=created.pk)
    assert (row.status, row.name, row.body) == ("open", NAME, BODY)
    assert [r.status for r in event_rows()] == ["done"]
    assert alerts.sent == []


def test_missing_alert_template_kills_the_subscription_row_but_not_the_inquiry(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    Template.objects.filter(key=ALERT_TEMPLATE).delete()
    created = received(ENTRY, ip=IP)
    drain()
    (row,) = event_rows()
    assert row.status == "dead"
    assert "NotFound" in row.last_error
    assert alerts_of(created.pk) == []
    kept = Inquiry.objects.get(pk=created.pk)
    assert (kept.status, kept.body) == ("open", BODY)


def test_transient_failure_retries_the_subscription_row_then_succeeds(
    in_hanbit: Sites, alerts: FakeChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = received(ENTRY, ip=IP)
    real = notify_service.send
    calls: list[str] = []

    def flaky(*args: object, **kwargs: object) -> Message:
        calls.append("x")
        if len(calls) == 1:
            raise Transient("잠깐 안 된다")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(notify_service, "send", flaky)
    worker.run_once("w")
    (row,) = event_rows()
    assert (row.status, row.attempts) == ("pending", 1)  # 재시도 대기
    assert alerts_of(created.pk) == []
    Outbox.objects.filter(pk=row.pk).update(due_at=row.created_at)  # 기다리지 않고 바로
    drain()
    assert [r.status for r in event_rows()] == ["done"]
    assert len(alerts_of(created.pk)) == len(STAFF_TO)
    assert Inquiry.objects.get(pk=created.pk).status == "open"


def test_failure_leaves_the_inquiry_and_its_event_when_the_row_was_purged(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    created = received(ENTRY, ip=IP)
    Inquiry.objects.filter(pk=created.pk).delete()  # 보관 파기가 먼저 지웠다
    drain()
    assert [r.status for r in event_rows()] == ["done"]
    assert Message.objects.count() == 0


def test_without_notify_setting_the_subscriber_does_nothing(
    in_hanbit: Sites, mail: FakeChannel
) -> None:
    created = received(ENTRY, ip=IP)
    drain()
    assert [r.status for r in event_rows()] == ["done"]
    assert alerts_of(created.pk) == []
    assert mail.sent == []


@pytest.mark.parametrize("missing", ["TEMPLATE", "TO"])
def test_a_half_set_notify_section_does_nothing(
    in_hanbit: Sites, alerts: FakeChannel, settings: LazySettings, missing: str
) -> None:
    notify = {"TEMPLATE": ALERT_TEMPLATE, "TO": list(STAFF_TO)}
    notify.pop(missing)
    settings.SANDCORP_KIT = inquiry_settings(limit=QUIET, NOTIFY=notify)
    created = received(ENTRY, ip=IP)
    drain()
    assert alerts_of(created.pk) == []
    assert [r.status for r in event_rows()] == ["done"]


def test_public_http_submission_triggers_the_alert_too(sites: Sites, alerts: FakeChannel) -> None:
    got = Client().post(
        "/kit/inquiry/submit/", json.dumps(INPUT), "application/json", headers=HANBIT
    )
    assert got.status_code == 201
    drain()
    with with_tenant(sites.hanbit):
        (created,) = Inquiry.objects.all()
        assert [m.recipient for m in alerts_of(created.pk)] == sorted(STAFF_TO)
    for sent in alerts.sent:
        assert not [p for p in PLAIN if p in sent.subject + sent.body]


def test_each_tenant_alerts_with_its_own_template_row(sites: Sites, alerts: FakeChannel) -> None:
    with with_tenant(sites.dasom):
        Template.objects.filter(key=ALERT_TEMPLATE).update(subject="다솜 새 문의")
        other = received(ENTRY, ip=IP)
    with with_tenant(sites.hanbit):
        mine = received(ENTRY, ip=IP)
    drain()
    assert sorted({s.subject for s in alerts.sent}) == ["다솜 새 문의", "새 문의(general)"]
    with with_tenant(sites.hanbit):
        assert len(alerts_of(mine.pk)) == len(STAFF_TO)
        assert alerts_of(other.pk) == []
    with with_tenant(sites.dasom):
        assert len(alerts_of(other.pk)) == len(STAFF_TO)
