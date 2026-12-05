"""문의 보관 정책 `inquiry.keep`(규약: spec/modules/inquiry.md 「보관」) — 접수 1년(기본)이
지난 문의만, 묶인 notify 메시지와 앱이 더한 사본 표와 함께 지운다. 원장·요약에는 개인정보가 없다."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from django.conf import LazySettings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.inquiry import retention as inquiry_retention
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, Inquiry
from sandcorp_kit.inquiry.retention import LINKS
from sandcorp_kit.inquiry.service import Submission, reply
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message
from sandcorp_kit.privacy import ledger_fake, retention
from sandcorp_kit.privacy.models import AccessLog, PurgeLog
from sandcorp_kit.privacy.retention import DeleteRows
from tests.inquiry.conftest import ALERT_TEMPLATE, QUIET, STAFF_TO
from tests.inquiry_helpers import (
    BODY,
    EMAIL,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    inquiry_settings,
    principal,
    received,
)
from tests.kit_testapp.models import InquiryDraft, InquiryNote

pytestmark = pytest.mark.django_db

TODAY = datetime(2026, 12, 5, 3, 0, tzinfo=UTC)
OLD = TODAY - timedelta(days=430)  # 1년 넘음
EDGE = TODAY - timedelta(days=364)  # 1년이 안 됨
IP = "198.51.100.7"
LABEL = Message._meta.label
DRAFT = InquiryDraft._meta.label


def entry(text: str = BODY) -> Submission:
    return Submission(name=NAME, email=EMAIL, phone=PHONE, body=text)


def at(when: datetime) -> Inquiry:
    """지금 접수하고 접수 시각을 `when` 으로 당긴다(옛 시각 사건은 수신 기한 밖이라 배달 안 됨)."""
    made = received(entry(), ip=IP)
    Inquiry.objects.filter(pk=made.pk).update(received_at=when)
    return made


def drafts_of(inquiry: Inquiry) -> list[DeleteRows]:
    return [DeleteRows(InquiryDraft.objects.filter(inquiry_id=inquiry.pk))]


@pytest.fixture
def alerts(settings: LazySettings, sites: Sites, mail: FakeChannel) -> FakeChannel:
    notify = {"TEMPLATE": ALERT_TEMPLATE, "TO": list(STAFF_TO), "ADMIN_URL": "https://a.test/{id}"}
    settings.SANDCORP_KIT = inquiry_settings(
        limit=QUIET, REPLY_TEMPLATE="inquiry_reply", NOTIFY=notify
    )
    return mail


def drain() -> None:
    worker.run_once("w")
    worker.run_once("w")


def purge() -> int:
    return retention.run_policy(inquiry_retention.policy(), TODAY)


def messages_of(inquiry: Inquiry) -> int:
    return Message.objects.filter(related_id=inquiry.pk).count()


# --- 정책 ---


def test_policy_is_registered_with_a_one_year_default(sites: Sites) -> None:
    registered = retention.policies()[inquiry_retention.NAME]
    assert (registered.model, registered.basis_field) == (Inquiry, "received_at")
    assert (registered.period, registered.action) == ("1y", "delete")
    assert registered.subject_links is not None


def test_period_follows_the_setting(settings: LazySettings, sites: Sites) -> None:
    settings.SANDCORP_KIT = inquiry_settings(limit=QUIET, RETENTION="2y")
    assert inquiry_retention.policy().period == "2y"


# --- 파기 ---


def test_only_inquiries_older_than_a_year_go_with_their_messages(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    old, edge, fresh = at(OLD), at(EDGE), at(TODAY - timedelta(days=3))
    drain()
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    reply(who, old.pk, "답장 내용입니다", idempotency_key="k1")
    drain()
    assert messages_of(old) == 3  # 알림 둘 + 답장
    kept = messages_of(edge), messages_of(fresh)
    assert purge() == 1
    assert list(Inquiry.objects.order_by("received_at").values_list("pk", flat=True)) == [
        edge.pk,
        fresh.pk,
    ]
    assert messages_of(old) == 0
    assert (messages_of(edge), messages_of(fresh)) == kept
    assert kept == (2, 2)
    assert purge() == 0  # 다시 돌려도 더 지울 것이 없다


def test_other_tenants_inquiries_are_left_alone(sites: Sites) -> None:
    with with_tenant(sites.dasom):
        theirs = at(OLD)
    with with_tenant(sites.hanbit):
        mine = at(OLD)
        assert purge() == 1
    with with_tenant(sites.dasom):
        assert list(Inquiry.objects.values_list("pk", flat=True)) == [theirs.pk]
    with with_tenant(sites.hanbit):
        assert not Inquiry.objects.filter(pk=mine.pk).exists()


# --- 앱이 더하는 파기 연결 ---


def test_a_linked_copy_table_is_purged_and_an_unlinked_one_stays(in_hanbit: Sites) -> None:
    old = at(OLD)
    fresh = at(TODAY - timedelta(days=3))
    for owner in (old, fresh):
        InquiryDraft.objects.create(inquiry_id=owner.pk, text=BODY)
        InquiryNote.objects.create(inquiry_id=owner.pk, text=BODY)
    with LINKS.override({"test.drafts": drafts_of}):
        assert purge() == 1
    assert list(InquiryDraft.objects.values_list("inquiry_id", flat=True)) == [fresh.pk]
    # 대조 — 연결을 안 더한 표는 문의가 지워져도 그대로 남는다(앱이 더하지 않으면 모듈은 모른다)
    assert sorted(InquiryNote.objects.values_list("inquiry_id", flat=True)) == sorted(
        [old.pk, fresh.pk]
    )


def test_without_any_added_link_the_copy_table_stays(in_hanbit: Sites) -> None:
    old = at(OLD)
    InquiryDraft.objects.create(inquiry_id=old.pk, text=BODY)
    assert purge() == 1
    assert InquiryDraft.objects.filter(inquiry_id=old.pk).exists()


def test_ledger_records_the_count_per_link_kind(in_hanbit: Sites, alerts: FakeChannel) -> None:
    old = at(OLD)
    drain()
    for text in ("a", "b"):
        InquiryDraft.objects.create(inquiry_id=old.pk, text=text)
    with LINKS.override({"test.drafts": drafts_of}):
        assert purge() == 1
    (line,) = ledger_fake.LINES
    assert (line.model, line.pk, line.policy, line.action) == (
        Inquiry._meta.label,
        old.pk,
        inquiry_retention.NAME,
        "delete",
    )
    assert Counter(link.model for link in line.links) == {LABEL: 2, DRAFT: 2}
    assert {link.action for link in line.links} == {"delete"}


def test_summary_and_ledger_exist_and_hold_no_personal_data(
    in_hanbit: Sites, alerts: FakeChannel
) -> None:
    old = at(OLD)
    drain()
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    reply(who, old.pk, "답장 내용입니다", idempotency_key="k1")
    with LINKS.override({"test.drafts": drafts_of}):
        assert purge() == 1
    log = PurgeLog.objects.get()
    assert (log.policy, log.model_label, log.count, log.action, log.replay) == (
        inquiry_retention.NAME,
        Inquiry._meta.label,
        1,
        "delete",
        False,
    )
    dumped = "\n".join(line.dumps() for line in ledger_fake.LINES)
    dumped += str(list(AuditEvent.objects.values())) + str(list(AccessLog.objects.values()))
    dumped += str(list(PurgeLog.objects.values()))
    leaked = [secret for secret in (*PLAIN, "답장 내용") if secret in dumped]
    assert leaked == []
