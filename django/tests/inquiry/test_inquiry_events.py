"""문의 사건을 앱이 구독하는 길(앱 A 꼴) — 접수 사건 → 구독자 → `privacy.reveal` 로 원문 → 전달.

모듈은 넘기는 일을 하지 않는다. 사건에는 id 만 있고, 원문은 스코프 + 사유를 지나야 나온다.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sandcorp_kit.core import events, outbox, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, ProcessedEvent
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.inquiry.events import RECEIVED
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.service import Submission
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.reveal import reveal
from tests.inquiry_helpers import BODY, EMAIL, NAME, PHONE, Sites, principal, received

pytestmark = pytest.mark.django_db

ENTRY = Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY)
IP = "198.51.100.8"
# 앱 A 의 전달 담당 — 원문 열람 스코프와 연락처 필드 공개를 함께 가진다.
FORWARDER = ("privacy.reveal", "inquiry.read_contact")


class Forwarded:
    """앱의 전달 대기열 한 칸(앱 A 가 자기 표에 두는 것). `scopes` = 구독자 주체의 스코프."""

    def __init__(self) -> None:
        self.items: list[dict[str, object]] = []
        self.scopes: tuple[str, ...] = FORWARDER


@pytest.fixture
def forwarded(sites: Sites) -> Iterator[Forwarded]:
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))
    queue = Forwarded()

    def forward(envelope: EventEnvelope) -> None:
        who = principal(sites.hanbit, *queue.scopes, sub="appa-forwarder")
        row = get_scoped(Inquiry, str(envelope.payload["id"]))
        queue.items.append(reveal(who, row, ["name", "email", "body"], reason="앱 A 로 전달"))

    subscriber(RECEIVED, group="appa.forward")(forward)
    yield queue


def test_subscriber_gets_the_id_and_reads_the_original_through_reveal(
    sites: Sites, forwarded: Forwarded
) -> None:
    with with_tenant(sites.hanbit):
        created = received(ENTRY, ip=IP)
    (row,) = Outbox.objects.filter(topic=events.TOPIC)
    assert row.payload["envelope"]["payload"] == {"id": created.pk}  # 사건엔 원문이 없다
    worker.run_once("w1")
    assert forwarded.items == [{"name": NAME, "email": EMAIL, "body": BODY}]
    with with_tenant(sites.hanbit):
        logs = list(AccessLog.objects.filter(action="reveal"))
    assert [(log.target_id, log.user_id, log.reason) for log in logs] == [
        (created.pk, "appa-forwarder", "앱 A 로 전달")
    ]
    assert logs[0].detail == {"fields": ["name", "email", "body"]}
    assert [r.status for r in Outbox.objects.filter(topic=events.TOPIC)] == ["done"]


def test_redelivery_forwards_once_and_reveals_once(sites: Sites, forwarded: Forwarded) -> None:
    with with_tenant(sites.hanbit):
        received(ENTRY, ip=IP)
    (row,) = Outbox.objects.filter(topic=events.TOPIC)
    worker.run_once("w1")
    Outbox.objects.filter(pk=row.pk).update(status="dead")  # 운영자가 다시 넣어도
    outbox.requeue(row.pk, actor="test")
    worker.run_once("w1")
    assert len(forwarded.items) == 1
    assert ProcessedEvent.objects.count() == 1
    with with_tenant(sites.hanbit):
        assert AccessLog.objects.filter(action="reveal").count() == 1


def test_without_the_reveal_scope_the_forwarder_gets_nothing_and_the_row_is_not_done(
    sites: Sites, forwarded: Forwarded
) -> None:
    forwarded.scopes = ("inquiry.read_contact",)  # privacy.reveal 이 없다
    with with_tenant(sites.hanbit):
        received(ENTRY, ip=IP)
    worker.run_once("w1")
    assert forwarded.items == []
    (row,) = Outbox.objects.filter(topic=events.TOPIC)
    assert row.status != "done"
    assert "InsufficientScope" in row.last_error
    with with_tenant(sites.hanbit):
        assert AccessLog.objects.filter(action="reveal").count() == 0


def test_without_the_field_scope_the_contact_fields_are_refused(
    sites: Sites, forwarded: Forwarded
) -> None:
    forwarded.scopes = ("privacy.reveal",)  # inquiry.read_contact 가 없다 — 이름·이메일은 못 연다
    with with_tenant(sites.hanbit):
        received(ENTRY, ip=IP)
    worker.run_once("w1")
    assert forwarded.items == []
    (row,) = Outbox.objects.filter(topic=events.TOPIC)
    assert "InvalidArgs" in row.last_error
    with with_tenant(sites.hanbit):
        assert AccessLog.objects.filter(action="reveal").count() == 0


def test_reveal_itself_refuses_without_scope_and_the_kind_of_error_is_stable(
    sites: Sites,
) -> None:
    with with_tenant(sites.hanbit):
        created = received(ENTRY, ip=IP)
        with pytest.raises(NotPermitted):
            reveal(principal(sites.hanbit), created, ["body"], reason="x")
        with pytest.raises(InvalidArgs):
            reveal(principal(sites.hanbit, "privacy.reveal"), created, ["name"], reason="x")
        got = reveal(principal(sites.hanbit, "privacy.reveal"), created, ["body"], reason="x")
    assert got == {"body": BODY}
