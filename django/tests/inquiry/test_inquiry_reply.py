"""메일 답장 — 서비스 `reply`·`reply_status` 파생 칸·HTTP `POST /kit/inquiry/<id>/reply`
(규약: spec/modules/inquiry.md 「답장」). 겹침(경합)은 `test_inquiry_reply_race.py`."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from django.apps import apps as django_apps
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import events, worker
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    Conflict,
    FeatureUnavailable,
    KitConfigError,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
)
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.inquiry import lists
from sandcorp_kit.inquiry.errors import IdempotencyConflict
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_READ, Inquiry
from sandcorp_kit.inquiry.service import Submission, answer, close, reply, reply_key
from sandcorp_kit.notify import service as notify_service
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry.conftest import REPLY_TEMPLATE
from tests.inquiry_helpers import (
    BODY,
    DASOM,
    EMAIL,
    HANBIT,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    inquiry_settings,
    lost_k1,
    principal,
    received,
    recovered,
    store,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ENTRY = Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY)
IP = "198.51.100.7"
TEXT = "안내드립니다. 월요일 오전에 방문해 주세요."
ANSWERED = "inquiry.inquiry.answered"


@pytest.fixture
def seen() -> list[EventEnvelope]:
    """`answered` 사건의 구독자 하나 — 구독 행이 있어야 사건마다 Outbox 행이 생긴다."""
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))
    got: list[EventEnvelope] = []

    def receive(envelope: EventEnvelope) -> None:
        got.append(envelope)

    subscriber(ANSWERED, group="t.inquiry_reply_seen")(receive)
    return got


def kim(sites: Sites) -> object:
    return principal(sites.hanbit, SCOPE_HANDLE, sub="kim")


def replies() -> list[Message]:
    """이 모듈이 쌓은 답장 Message(지금 테넌트 문맥)."""
    found = Message.objects.filter(idempotency_key__startswith="inquiry.reply:")
    return list(found.order_by("pk"))


def answered_events(pk: str) -> int:
    return sum(
        1
        for r in Outbox.objects.filter(topic=events.TOPIC)
        if r.payload["envelope"]["name"] == ANSWERED
        and r.payload["envelope"]["payload"]["id"] == pk
    )


def audit_count(action: str) -> int:
    return AuditEvent.objects.filter(action=action, kind=AuditEvent.Kind.CHANGE).count()


def set_message(message: Message, status: str) -> None:
    Message.objects.filter(pk=message.pk).update(status=status)


def row_of(pk: str) -> Inquiry:
    return Inquiry.objects.get(pk=pk)


# --- 서비스: 첫 답장·멱등 ---


def test_reply_queues_one_mail_marks_answered_and_binds_the_message(
    in_hanbit: Sites, mail: FakeChannel, seen: list[EventEnvelope]
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    done = reply(who, created.pk, TEXT, idempotency_key="k1")
    assert (done.inquiry.status, done.inquiry.handled_by) == ("answered", "kim")
    assert done.inquiry.answered_at is not None
    message = done.message
    assert message.idempotency_key == f"inquiry.reply:{created.pk}:k1"
    assert (message.recipient, message.related_type, message.related_id) == (
        EMAIL,
        "kit_inquiry.inquiry",
        created.pk,
    )
    assert message.vars == {"body": TEXT, "id": created.pk}
    assert row_of(created.pk).reply_message_id == message.pk
    worker.run_once("w")
    (sent,) = mail.sent
    assert (sent.recipient, sent.body, sent.subject) == (EMAIL, TEXT, f"문의 답장 {created.pk}")
    assert Message.objects.get(pk=message.pk).status == "accepted"
    # 처리 표시 한 번: 감사·접속기록·사건이 각각 한 줄
    assert audit_count("inquiry.replied") == 1
    (log,) = AccessLog.objects.filter(action="update", target_id=created.pk)
    assert log.detail == {"edge": "reply", "resend": False}
    assert answered_events(created.pk) == 1


def test_same_key_again_is_one_mail_and_one_transition(
    in_hanbit: Sites, mail: FakeChannel, seen: list[EventEnvelope]
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    first = reply(who, created.pk, TEXT, idempotency_key="k1")
    again = reply(who, created.pk, TEXT, idempotency_key="k1")
    assert again.message.pk == first.message.pk
    assert again.inquiry.status == "answered"
    worker.run_once("w")
    assert len(mail.sent) == 1
    assert len(replies()) == 1
    assert (audit_count("inquiry.replied"), answered_events(created.pk)) == (1, 1)
    assert AccessLog.objects.filter(action="update", target_id=created.pk).count() == 1


def test_lost_response_then_same_key_returns_the_first_message_even_when_answered_or_closed(
    in_hanbit: Sites, mail: FakeChannel
) -> None:
    """커밋 직후 응답이 사라진 뒤의 같은 키 재호출 — 문의가 이미 `answered`(나중엔 `closed`)여도
    `Conflict` 가 아니라 앞 Message 다(완료 기록을 상태 검사보다 먼저 본다)."""
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    first = reply(who, created.pk, TEXT, idempotency_key="k1")
    assert row_of(created.pk).status == "answered"
    assert reply(who, created.pk, TEXT, idempotency_key="k1").message.pk == first.message.pk
    close(who, created.pk)
    again = reply(who, created.pk, TEXT, idempotency_key="k1")
    assert (again.message.pk, again.inquiry.status) == (first.message.pk, "closed")
    assert len(replies()) == 1


def test_same_outer_key_on_two_inquiries_sends_one_mail_each(
    in_hanbit: Sites, mail: FakeChannel
) -> None:
    one = received(ENTRY, ip=IP)
    two = received(Submission(name="김영희", email="kim@example.com", body="다른 문의"), ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    a = reply(who, one.pk, "하나", idempotency_key="same")
    b = reply(who, two.pk, "둘", idempotency_key="same")
    assert a.message.pk != b.message.pk
    assert (a.message.recipient, b.message.recipient) == (EMAIL, "kim@example.com")
    assert a.message.idempotency_key != b.message.idempotency_key
    worker.run_once("w")
    assert sorted(s.body for s in mail.sent) == ["둘", "하나"]
    assert row_of(one.pk).reply_message_id == a.message.pk
    assert row_of(two.pk).reply_message_id == b.message.pk


def test_key_used_outside_the_module_with_another_related_is_a_conflict_with_no_mail(
    in_hanbit: Sites, mail: FakeChannel, seen: list[EventEnvelope]
) -> None:
    created = received(ENTRY, ip=IP)
    notify_service.send(
        REPLY_TEMPLATE,
        to=EMAIL,
        vars={"body": TEXT, "id": created.pk},
        idempotency_key=reply_key(created.pk, "k1"),  # `related` 가 없다 — 모듈 밖이 먼저 썼다
    )
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    with pytest.raises(IdempotencyConflict) as error:
        reply(who, created.pk, TEXT, idempotency_key="k1")
    assert isinstance(error.value, Conflict)
    assert (error.value.code, error.value.status) == ("idempotency_conflict", 409)
    assert len(replies()) == 1  # 모듈 밖이 쓴 한 건뿐 — 새 메일 없음
    after = row_of(created.pk)
    assert (after.status, after.reply_message_id) == ("open", None)
    assert (audit_count("inquiry.replied"), answered_events(created.pk)) == (0, 0)


def test_same_key_with_another_body_or_recipient_is_a_conflict_and_nothing_changes(
    in_hanbit: Sites, mail: FakeChannel
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    first = reply(who, created.pk, TEXT, idempotency_key="k1")
    with pytest.raises(IdempotencyConflict):
        reply(who, created.pk, "다른 본문", idempotency_key="k1")
    moved = row_of(created.pk)
    moved.email = "other@example.com"
    moved.save(update_fields=["email"])
    with pytest.raises(IdempotencyConflict):  # 수신자가 달라졌다
        reply(who, created.pk, TEXT, idempotency_key="k1")
    assert [m.pk for m in replies()] == [first.message.pk]
    assert row_of(created.pk).reply_message_id == first.message.pk


# --- 서비스: 상태·이메일 ---


def test_inquiry_without_email_is_rejected_and_stays_open_but_can_be_answered(
    in_hanbit: Sites, mail: FakeChannel
) -> None:
    created = received(Submission(name=NAME, phone=PHONE, body=BODY), ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    with pytest.raises(Rejected) as error:
        reply(who, created.pk, TEXT, idempotency_key="k1")
    assert error.value.fields == {"email": ["required"]}
    assert (row_of(created.pk).status, replies()) == ("open", [])
    assert answer(who, created.pk).status == "answered"  # `answer` 만 된다
    with pytest.raises(IllegalTransition):  # 메일 없이 처리 표시만 된 문의
        reply(who, created.pk, TEXT, idempotency_key="k2")
    assert replies() == []


def test_reply_on_a_closed_inquiry_is_a_conflict(in_hanbit: Sites, mail: FakeChannel) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    close(who, created.pk)
    with pytest.raises(IllegalTransition) as error:
        reply(who, created.pk, TEXT, idempotency_key="k1")
    assert error.value.extra == {"current": "closed", "edge": "reply"}
    assert replies() == []


def test_unreadable_email_is_needs_human_with_no_mail_and_recovers_with_the_key(
    sites: Sites, mail: FakeChannel
) -> None:
    pk = store(sites.hanbit)  # k1 으로 봉인한 문의
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    with lost_k1(), with_tenant(sites.hanbit):
        with pytest.raises(NeedsHuman):
            reply(who, pk, TEXT, idempotency_key="k1")
        assert (row_of(pk).status, replies()) == ("open", [])
    with recovered(), with_tenant(sites.hanbit):
        done = reply(who, pk, TEXT, idempotency_key="k1")
        assert done.message.recipient == EMAIL


def test_scope_tenant_and_input_checks_come_before_any_mail(
    sites: Sites, mail: FakeChannel
) -> None:
    with with_tenant(sites.hanbit):
        created = received(ENTRY, ip=IP)
        with pytest.raises(NotPermitted):
            reply(principal(sites.hanbit, SCOPE_READ), created.pk, TEXT, idempotency_key="k1")
        who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
        with pytest.raises(Rejected) as blank:
            reply(who, created.pk, "  ", idempotency_key="")
        assert blank.value.fields == {"body": ["required"], "idempotency_key": ["required"]}
        with pytest.raises(Rejected) as long:
            reply(who, created.pk, TEXT, idempotency_key="k" * 101)
        assert long.value.fields == {"idempotency_key": ["too_long"]}
        assert replies() == []
        ok = reply(who, created.pk, TEXT, idempotency_key="k" * 100)  # 100자까지
        assert ok.message.idempotency_key.endswith("k" * 100)
    with with_tenant(sites.dasom):  # 남의 테넌트의 문의는 없는 것과 같다
        with pytest.raises(NotFound):
            reply(principal(sites.dasom, SCOPE_HANDLE), created.pk, TEXT, idempotency_key="k1")
        assert replies() == []


def test_missing_reply_template_setting_or_template_row_is_a_config_error(
    in_hanbit: Sites, mail: FakeChannel, settings: object
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    settings.SANDCORP_KIT = inquiry_settings(REPLY_TEMPLATE="no_such_template")  # type: ignore[attr-defined]
    with pytest.raises(KitConfigError, match="no_such_template"):
        reply(who, created.pk, TEXT, idempotency_key="k1")
    settings.SANDCORP_KIT = inquiry_settings(REPLY_TEMPLATE="")  # type: ignore[attr-defined]
    with pytest.raises(KitConfigError, match="REPLY_TEMPLATE"):
        reply(who, created.pk, TEXT, idempotency_key="k1")
    assert (row_of(created.pk).status, replies()) == ("open", [])


def test_without_notify_reply_is_501_but_answer_and_close_work(
    in_hanbit: Sites, mail: FakeChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = received(ENTRY, ip=IP)
    two = received(ENTRY, ip=IP)
    real = django_apps.is_installed
    monkeypatch.setattr(
        django_apps, "is_installed", lambda name: name != "sandcorp_kit.notify" and real(name)
    )
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    with pytest.raises(FeatureUnavailable) as error:
        reply(who, one.pk, TEXT, idempotency_key="k1")
    assert (error.value.status, error.value.code) == (501, "feature_unavailable")
    assert answer(who, one.pk).status == "answered"
    assert close(who, two.pk).status == "closed"


# --- 서비스: 발송 상태(reply_status)·재전송 ---


def test_failed_mail_shows_as_failed_and_resends_with_a_new_key(
    in_hanbit: Sites, mail: FakeChannel, seen: list[EventEnvelope]
) -> None:
    from sandcorp_kit.core.errors import Rejected as Permanent

    created = received(ENTRY, ip=IP)
    other = received(Submission(name="김영희", email="kim@example.com", body="다른 문의"), ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    reader = principal(in_hanbit.hanbit, SCOPE_READ)
    first = reply(who, created.pk, TEXT, idempotency_key="k1")
    mail.fail = [Permanent("550 없는 주소")]
    worker.run_once("w")
    assert Message.objects.get(pk=first.message.pk).status == "failed"

    def shown(**params: str) -> dict[str, str]:
        page = lists.run(reader, params)
        assert "items" in page
        return {str(item["id"]): str(item["reply_status"]) for item in page["items"]}

    assert shown() == {created.pk: "failed", other.pk: "none"}
    assert list(shown(**{"filter[reply_status]": "failed"})) == [created.pk]
    assert sorted(shown(**{"filter[reply_status__in]": "none,failed"})) == sorted(
        [created.pk, other.pk]
    )
    assert sorted(shown(**{"filter[reply_status__in]": "none,sent"})) == [other.pk]
    # 새 키로 다시 보낸다 — 새 Message, 옛 Message 는 남고 상태 전이·사건은 없다
    second = reply(who, created.pk, TEXT, idempotency_key="k2")
    assert second.message.pk != first.message.pk
    assert second.inquiry.status == "answered"
    assert row_of(created.pk).reply_message_id == second.message.pk
    assert [m.pk for m in replies()] == [first.message.pk, second.message.pk]
    assert Message.objects.get(pk=first.message.pk).status == "failed"
    assert reply(who, created.pk, TEXT, idempotency_key="k2").message.pk == second.message.pk
    assert shown()[created.pk] == "pending"
    worker.run_once("w")
    assert [s.recipient for s in mail.sent] == [EMAIL]  # 두 번째 메일만 나갔다
    assert shown()[created.pk] == "sent"
    assert (audit_count("inquiry.replied"), audit_count("inquiry.reply_resent")) == (1, 1)
    assert answered_events(created.pk) == 1
    resent = [
        log.detail
        for log in AccessLog.objects.filter(action="update", target_id=created.pk).order_by("pk")
    ]
    assert resent == [{"edge": "reply", "resend": False}, {"edge": "reply", "resend": True}]


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_failed_or_cancelled_mail_can_be_resent(
    in_hanbit: Sites, mail: FakeChannel, status: str
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    first = reply(who, created.pk, TEXT, idempotency_key="k1")
    set_message(first.message, status)
    second = reply(who, created.pk, TEXT, idempotency_key="k2")
    assert row_of(created.pk).reply_message_id == second.message.pk != first.message.pk


@pytest.mark.parametrize(
    ("status", "raised"),
    [
        ("unknown", NeedsHuman),
        ("queued", IllegalTransition),
        ("sending", IllegalTransition),
        ("accepted", IllegalTransition),
        ("delivered", IllegalTransition),
    ],
)
def test_other_mail_states_never_resend(
    in_hanbit: Sites, mail: FakeChannel, status: str, raised: type[Exception]
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    first = reply(who, created.pk, TEXT, idempotency_key="k1")
    set_message(first.message, status)
    with pytest.raises(raised):
        reply(who, created.pk, TEXT, idempotency_key="k2")
    assert [m.pk for m in replies()] == [first.message.pk]  # 새 메일 0
    assert row_of(created.pk).reply_message_id == first.message.pk


@pytest.mark.parametrize(
    ("status", "shown"),
    [
        ("queued", "pending"),
        ("sending", "pending"),
        ("accepted", "sent"),
        ("delivered", "sent"),
        ("failed", "failed"),
        ("cancelled", "failed"),
        ("unknown", "needs_check"),
    ],
)
def test_reply_status_follows_the_linked_message(
    in_hanbit: Sites, mail: FakeChannel, status: str, shown: str
) -> None:
    created = received(ENTRY, ip=IP)
    who = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    set_message(reply(who, created.pk, TEXT, idempotency_key="k1").message, status)
    reader = principal(in_hanbit.hanbit, SCOPE_READ)
    page = lists.run(reader, {"filter[reply_status]": shown})
    assert "items" in page
    assert [(i["id"], i["reply_status"]) for i in page["items"]] == [(created.pk, shown)]
    gone = lists.run(reader, {"filter[reply_status]": "none"})
    assert "items" in gone
    assert gone["items"] == []


def test_list_rejects_an_unknown_reply_status_and_still_refuses_sealed_columns(
    in_hanbit: Sites, mail: FakeChannel
) -> None:
    from sandcorp_kit.core.errors import InvalidFilter

    reader = principal(in_hanbit.hanbit, SCOPE_READ)
    with pytest.raises(InvalidFilter) as error:
        lists.run(reader, {"filter[reply_status]": "bogus"})
    assert error.value.fields == {"filter[reply_status]": ["invalid_filter"]}
    with pytest.raises(InvalidFilter):
        lists.run(reader, {"filter[body]": "x"})


# --- HTTP ---


def post(client: Client, path: str, data: object, headers: dict[str, str] = HANBIT) -> Response:
    return client.post(path, json.dumps(data), "application/json", headers=headers)


def hanbit_replies(sites: Sites) -> list[Message]:
    with with_tenant(sites.hanbit):
        return replies()


def make(sites: Sites) -> Inquiry:
    with with_tenant(sites.hanbit):
        return received(ENTRY, ip=IP)


def test_http_reply_returns_the_state_and_the_same_key_the_same_message(
    sites: Sites, mail: FakeChannel
) -> None:
    created = make(sites)
    client = sites.staff(SCOPE_HANDLE, name="kim")
    got = post(client, f"/kit/inquiry/{created.pk}/reply", {"body": TEXT, "idempotency_key": "k1"})
    assert got.status_code == 200
    body = got.json()
    assert (body["id"], body["status"], body["reply_status"]) == (created.pk, "answered", "pending")
    assert body["handled_by"] and body["answered_at"] and body["reply_message_id"]
    assert set(body) == {
        "id",
        "status",
        "answered_at",
        "closed_at",
        "handled_by",
        "reply_message_id",
        "reply_status",
    }
    again = post(
        client, f"/kit/inquiry/{created.pk}/reply/", {"body": TEXT, "idempotency_key": "k1"}
    )
    assert again.status_code == 200
    assert again.json()["reply_message_id"] == body["reply_message_id"]
    assert len(hanbit_replies(sites)) == 1
    for plain in (*PLAIN, EMAIL):  # 응답에 이름·연락처·본문이 없다(답장 본문은 직원이 쓴 것)
        assert plain not in got.content.decode()
    with with_tenant(sites.hanbit):
        assert AccessLog.objects.filter(action="update", target_id=created.pk).count() == 1


def test_http_reply_list_shows_reply_status_and_filters_by_it(
    sites: Sites, mail: FakeChannel
) -> None:
    created = make(sites)
    with with_tenant(sites.hanbit):
        other = received(ENTRY, ip=IP)
    post(
        sites.staff(SCOPE_HANDLE, name="kim"),
        f"/kit/inquiry/{created.pk}/reply",
        {"body": TEXT, "idempotency_key": "k1"},
    )
    reader = sites.staff(SCOPE_READ, name="reader")
    page = reader.get("/kit/inquiry/", headers=HANBIT).json()
    assert {i["id"]: i["reply_status"] for i in page["items"]} == {
        created.pk: "pending",
        other.pk: "none",
    }
    got = reader.get("/kit/inquiry/?filter[reply_status]=pending", headers=HANBIT).json()
    assert [i["id"] for i in got["items"]] == [created.pk]
    bad = reader.get("/kit/inquiry/?filter[reply_status]=bogus", headers=HANBIT)
    assert (bad.status_code, bad.json()["error"]) == (400, "invalid_filter")


def test_http_reply_needs_login_and_the_handle_scope(sites: Sites, mail: FakeChannel) -> None:
    created = make(sites)
    path = f"/kit/inquiry/{created.pk}/reply"
    data = {"body": TEXT, "idempotency_key": "k1"}
    assert post(Client(), path, data).status_code == 401
    assert post(sites.staff(SCOPE_READ, name="reader"), path, data).status_code == 403
    assert post(sites.staff(SCOPE_READ, name="reader2"), path, "not json").status_code == 403
    assert hanbit_replies(sites) == []


def test_http_reply_other_tenant_unknown_closed_and_input_errors(
    sites: Sites, mail: FakeChannel
) -> None:
    created = make(sites)
    data = {"body": TEXT, "idempotency_key": "k1"}
    lee = sites.staff(SCOPE_HANDLE, tenant=sites.dasom, name="lee")
    assert post(lee, f"/kit/inquiry/{created.pk}/reply", data, DASOM).status_code == 404
    client = sites.staff(SCOPE_HANDLE, name="kim")
    assert post(client, "/kit/inquiry/nosuch/reply", data).status_code == 404
    path = f"/kit/inquiry/{created.pk}/reply"
    assert post(client, path, {**data, "extra": 1}).status_code == 400
    assert post(client, path, {"body": 3, "idempotency_key": "k1"}).status_code == 400
    assert client.post(path, "{", "application/json", headers=HANBIT).status_code == 400
    empty = post(client, path, {"body": "", "idempotency_key": "k1"})
    assert (empty.status_code, empty.json()["fields"]) == (400, {"body": ["required"]})
    assert client.get(path, headers=HANBIT).status_code == 405
    assert hanbit_replies(sites) == []
    post(client, f"/kit/inquiry/{created.pk}/close", {})
    shut = post(client, path, data)
    assert (shut.status_code, shut.json()["error"]) == (409, "illegal_transition")
    assert hanbit_replies(sites) == []


def test_http_conflicting_key_is_409_idempotency_conflict(sites: Sites, mail: FakeChannel) -> None:
    created = make(sites)
    client = sites.staff(SCOPE_HANDLE, name="kim")
    path = f"/kit/inquiry/{created.pk}/reply"
    assert post(client, path, {"body": TEXT, "idempotency_key": "k1"}).status_code == 200
    clash = post(client, path, {"body": "다른 본문", "idempotency_key": "k1"})
    assert (clash.status_code, clash.json()["error"]) == (409, "idempotency_conflict")


def test_http_without_notify_reply_is_501_but_answer_works(
    sites: Sites, mail: FakeChannel, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = make(sites)
    real = django_apps.is_installed
    monkeypatch.setattr(
        django_apps, "is_installed", lambda name: name != "sandcorp_kit.notify" and real(name)
    )
    client = sites.staff(SCOPE_HANDLE, name="kim")
    got = post(client, f"/kit/inquiry/{created.pk}/reply", {"body": TEXT, "idempotency_key": "k1"})
    assert (got.status_code, got.json()["error"]) == (501, "feature_unavailable")
    assert post(client, f"/kit/inquiry/{created.pk}/answer", {}).status_code == 200
