"""`reply` 겹침 셋 — 두 연결이 같은 문의에 겹쳐도 커밋된 답장 메일과 `reply_message_id` 가
어긋나지 않는다(규약: spec/modules/inquiry.md 「답장」). 경합은 PostgreSQL·MySQL 에서만 약속한다.

겹침은 고정 대기 없이 만든다 — 다른 연결이 첫 연결의 잠금(`reply` 는 시작에서 문의 행을 먼저
잠근다)을 기다리기 시작한 것을 보고서야 첫 연결이 커밋한다(`wait_for_lock_wait`).
(ⓐ) reply 대 close 두 순서 (ⓑ) 다른 키 reply 대 reply
(ⓒ) 실패한 메일의 동시 재전송(다른 새 키).
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import pytest
from django.db import connection

from sandcorp_kit.core import events
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.inquiry import service
from sandcorp_kit.inquiry.events import ANSWERED, CLOSED
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, Inquiry
from sandcorp_kit.inquiry.service import Submission, answer, close, reply, reply_key
from sandcorp_kit.notify.delivery import TOPIC as NOTIFY_TOPIC
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message
from tests.inquiry.test_inquiry_race import wait_for_lock_wait
from tests.inquiry_helpers import BODY, EMAIL, NAME, Sites, principal, received
from tests.state_backends import lock_waiters, wait_for

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 시험은 PostgreSQL·MySQL"),
]

ENTRY = Submission(name=NAME, email=EMAIL, body=BODY)
TEXT = "안내드립니다."
WAIT = 12


@pytest.fixture
def listening() -> None:
    """사건 구독자 — 구독 행이 있어야 사건마다 Outbox 행이 생긴다."""
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))

    def receive(envelope: EventEnvelope) -> None:
        return None

    for name in (ANSWERED, CLOSED):
        subscriber(name, group="t.inquiry_reply_race")(receive)


@pytest.fixture(autouse=True)
def _mail(mail: FakeChannel) -> FakeChannel:
    return mail


def reply_messages() -> list[Message]:
    found = Message.objects.filter(idempotency_key__startswith="inquiry.reply:")
    return list(found.order_by("pk"))


def queued_message_ids() -> set[int]:
    """notify Outbox 에 쌓인 Message id."""
    rows = Outbox.objects.filter(topic=NOTIFY_TOPIC)
    return {int(r.payload["message_id"]) for r in rows}


def run_in(
    sites: Sites, verdicts: dict[str, object], name: str, call: Callable[[], object]
) -> None:
    """한 연결에서 호출 — 성공이면 결과, 키 오류면 그 코드를 `verdicts[name]` 에 둔다."""
    try:
        with with_tenant(sites.hanbit):
            verdicts[name] = call()
    except KitError as error:
        verdicts[name] = error.code
    except BaseException as error:  # 시험이 본다
        verdicts[name] = error
    finally:
        connection.close()


def prime(sites: Sites) -> tuple[Inquiry, Principal]:
    """사슬 머리(감사·접속기록)를 먼저 만들고 대상 문의를 접수한다."""
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    with with_tenant(sites.hanbit):
        answer(who, received(ENTRY, ip="198.51.100.2").pk)
        return received(ENTRY, ip="198.51.100.1"), who


# --- (ⓐ) reply 대 close ---


def test_reply_after_a_committed_close_is_a_conflict_and_leaves_no_mail(
    sites: Sites, listening: None, mail: FakeChannel
) -> None:
    """reply 는 시작에서 문의 행을 잠그고 읽는다 — 먼저 커밋된 close 를 보고 메일을 쌓지 않는다."""
    target, who = prime(sites)
    with with_tenant(sites.hanbit):
        close(who, target.pk)
        with pytest.raises(KitError) as refused:
            reply(who, target.pk, TEXT, idempotency_key="k1")
        assert refused.value.code == "illegal_transition"
        row = Inquiry.objects.get(pk=target.pk)
        assert (row.status, row.reply_message_id, row.answered_at) == ("closed", None, None)
        assert reply_messages() == []  # 커밋된 답장 메일 0
        assert queued_message_ids() == set()
    names = [
        r.payload["envelope"]["name"]
        for r in Outbox.objects.filter(topic=events.TOPIC)
        if r.payload["envelope"]["payload"]["id"] == target.pk
    ]
    assert names == ["inquiry.inquiry.closed"]  # 닫힘 하나뿐, answered 없음
    assert mail.sent == []


def test_reply_commits_first_then_close_waiting_on_the_row_also_succeeds(
    sites: Sites, listening: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """순서 2 — reply 가 UPDATE 를 쓰고 커밋하기 전에 멈춘 사이 close 가 잠금을 기다린다."""
    target, who = prime(sites)
    held = threading.Event()
    waited: list[bool] = []
    real_audit = service._audit

    def audited(action: str, inquiry: Inquiry) -> None:
        real_audit(action, inquiry)
        if action == service.AUDIT_REPLIED and inquiry.pk == target.pk:
            held.set()
            waited.append(wait_for_lock_wait(WAIT))

    monkeypatch.setattr(service, "_audit", audited)
    verdicts: dict[str, object] = {}
    one = threading.Thread(
        target=run_in,
        args=(sites, verdicts, "reply", lambda: reply(who, target.pk, TEXT, idempotency_key="k1")),
    )
    one.start()
    assert held.wait(WAIT)
    two = threading.Thread(
        target=run_in, args=(sites, verdicts, "close", lambda: close(who, target.pk))
    )
    two.start()
    one.join(timeout=WAIT)
    two.join(timeout=WAIT)
    assert waited == [True]  # close 가 정말 잠금을 기다렸다
    assert not isinstance(verdicts["reply"], (str, BaseException)), verdicts
    assert getattr(verdicts["close"], "status", None) == "closed", verdicts
    with with_tenant(sites.hanbit):
        (message,) = reply_messages()  # 커밋된 답장 메일 1통
        row = Inquiry.objects.get(pk=target.pk)
        assert (row.status, row.reply_message_id) == ("closed", message.pk)
        assert row.answered_at is not None and row.closed_at is not None
        assert queued_message_ids() == {message.pk}


# --- (ⓑ) 다른 키 reply 대 reply ---


def first_holds_until_second_waits(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """먼저 문의 행을 잠근 reply 가 Message 를 쌓은 뒤, 다른 reply 가 그 잠금을 기다리기 시작한 것을
    보고서야 커밋으로 간다(잠금 대기 사건) — 결과 목록에 기다림이 있었는지 남는다."""
    waited: list[bool] = []
    real_send = service._send

    def holding(*args: object, **kwargs: object) -> Message:
        message = real_send(*args, **kwargs)  # type: ignore[arg-type]
        waited.append(wait_for_lock_wait(WAIT))
        return message

    monkeypatch.setattr(service, "_send", holding)
    return waited


def test_two_replies_with_different_keys_commit_exactly_one_message(
    sites: Sites, listening: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, who = prime(sites)
    waited = first_holds_until_second_waits(monkeypatch)
    verdicts: dict[str, object] = {}
    pair = [
        threading.Thread(
            target=run_in,
            args=(
                sites,
                verdicts,
                key,
                lambda key=key: reply(who, target.pk, TEXT, idempotency_key=key),
            ),
        )
        for key in ("ka", "kb")
    ]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(timeout=WAIT * 2)
    assert waited == [True]  # 둘째는 첫째의 문의 행 잠금을 기다렸다(Message 를 쌓지 않았다)
    won = [k for k, v in verdicts.items() if not isinstance(v, (str, BaseException))]
    lost = [k for k, v in verdicts.items() if v == "illegal_transition"]
    assert len(verdicts) == 2 and len(won) == 1 and len(lost) == 1, verdicts
    winner = verdicts[won[0]]
    with with_tenant(sites.hanbit):
        (message,) = reply_messages()  # `related` 가 걸린 답장 Message 는 정확히 1건
        assert message.idempotency_key == reply_key(target.pk, won[0])
        assert winner.message.pk == message.pk  # type: ignore[attr-defined]
        row = Inquiry.objects.get(pk=target.pk)
        assert (row.status, row.reply_message_id) == ("answered", message.pk)
        assert not Message.objects.filter(idempotency_key=reply_key(target.pk, lost[0])).exists()
        assert queued_message_ids() == {message.pk}  # 패자의 Outbox 도 없다
    answered = [
        r
        for r in Outbox.objects.filter(topic=events.TOPIC)
        if r.payload["envelope"]["name"] == "inquiry.inquiry.answered"
        and r.payload["envelope"]["payload"]["id"] == target.pk
    ]
    assert len(answered) == 1  # 전이 사건도 한 번


# --- (ⓒ) 실패한 메일의 동시 재전송 ---


def test_two_resends_with_new_keys_commit_exactly_one_new_message(
    sites: Sites, listening: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, who = prime(sites)
    with with_tenant(sites.hanbit):
        first = reply(who, target.pk, TEXT, idempotency_key="k1").message
        Message.objects.filter(pk=first.pk).update(status="failed")  # 영구 실패한 첫 메일
    waited = first_holds_until_second_waits(monkeypatch)
    verdicts: dict[str, object] = {}
    pair = [
        threading.Thread(
            target=run_in,
            args=(
                sites,
                verdicts,
                key,
                lambda key=key: reply(who, target.pk, TEXT, idempotency_key=key),
            ),
        )
        for key in ("kb", "kc")
    ]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(timeout=WAIT * 2)
    assert waited == [True]  # 둘째는 첫째의 문의 행 잠금을 기다렸다(Message 를 쌓지 않았다)
    won = [k for k, v in verdicts.items() if not isinstance(v, (str, BaseException))]
    lost = [k for k, v in verdicts.items() if v == "illegal_transition"]
    assert len(verdicts) == 2 and len(won) == 1 and len(lost) == 1, verdicts
    with with_tenant(sites.hanbit):
        messages = reply_messages()
        assert len(messages) == 2  # 옛 failed + 승자 하나
        newest = messages[-1]
        assert (messages[0].pk, messages[0].status) == (first.pk, "failed")
        assert newest.idempotency_key == reply_key(target.pk, won[0])
        row = Inquiry.objects.get(pk=target.pk)
        assert (row.status, row.reply_message_id) == ("answered", newest.pk)
        assert not Message.objects.filter(idempotency_key=reply_key(target.pk, lost[0])).exists()
        assert queued_message_ids() == {first.pk, newest.pk}


def test_the_losing_resend_retried_with_its_own_key_is_still_refused_not_sent(
    sites: Sites, listening: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """졌던 키로 다시 와도 승자의 메일이 이미 나가는 중(queued)이라 새 메일은 없다."""
    target, who = prime(sites)
    with with_tenant(sites.hanbit):
        first = reply(who, target.pk, TEXT, idempotency_key="k1").message
        Message.objects.filter(pk=first.pk).update(status="failed")
        reply(who, target.pk, TEXT, idempotency_key="kb")
        with pytest.raises(KitError) as refused:
            reply(who, target.pk, TEXT, idempotency_key="kc")  # 승자 메일은 queued
        assert refused.value.code == "illegal_transition"
        assert len(reply_messages()) == 2


# --- (ⓓ) 같은 키 reply 대 reply — MySQL REPEATABLE READ 에서도 패자가 승자의 결과를 본다 ---


@pytest.fixture
def repeatable_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """새로 여는 연결(두 스레드)을 MySQL REPEATABLE READ 로 연다 — 첫 읽기에서 스냅숏이 굳는다.
    Django 기본(READ COMMITTED)에서는 드러나지 않는 옛 스냅숏 재조회를 잡는다."""
    if connection.vendor == "mysql":
        options = {
            **connection.settings_dict.get("OPTIONS", {}),
            "isolation_level": "repeatable read",
        }
        monkeypatch.setitem(connection.settings_dict, "OPTIONS", options)


def test_same_key_replies_overlapping_under_repeatable_read_both_return_the_one_message(
    sites: Sites, listening: None, repeatable_read: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """첫 호출이 쓰고 커밋 전에 멈춘 사이 둘째가 같은 키 INSERT 로 잠금을 기다린다 — 첫 호출이
    커밋하면 둘째는 유일 충돌·0행 UPDATE 를 거쳐도 커밋된 승자를 읽어 같은 결과를 돌려준다."""
    target, who = prime(sites)
    held = threading.Event()
    waited: list[bool] = []
    real_audit = service._audit

    def audited(action: str, inquiry: Inquiry) -> None:
        real_audit(action, inquiry)
        if action == service.AUDIT_REPLIED and inquiry.pk == target.pk:
            held.set()
            waited.append(wait_for_lock_wait(WAIT))

    monkeypatch.setattr(service, "_audit", audited)
    verdicts: dict[str, object] = {}

    def call() -> object:
        return reply(who, target.pk, TEXT, idempotency_key="same")

    one = threading.Thread(target=run_in, args=(sites, verdicts, "one", call))
    one.start()
    assert held.wait(WAIT)
    two = threading.Thread(target=run_in, args=(sites, verdicts, "two", call))
    two.start()
    one.join(timeout=WAIT * 2)
    two.join(timeout=WAIT * 2)
    assert waited == [True]  # 둘째가 정말 잠금을 기다렸다
    assert len(verdicts) == 2 and not any(
        isinstance(v, (str, BaseException)) for v in verdicts.values()
    ), verdicts
    with with_tenant(sites.hanbit):
        (message,) = reply_messages()  # 답장 메일 1통
        assert {v.message.pk for v in verdicts.values()} == {message.pk}  # type: ignore[attr-defined]
        assert queued_message_ids() == {message.pk}
        row = Inquiry.objects.get(pk=target.pk)
        assert (row.status, row.reply_message_id) == ("answered", message.pk)


def test_a_loser_with_another_key_and_a_duplicate_of_the_winner_do_not_deadlock(
    sites: Sites, listening: None, repeatable_read: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """세 연결 — W(키 k)가 문의 행을 쥔 채 멈춘 사이 A(키 j)와 B(키 k, W 의 중복)가 함께 기다린다.
    잠금 순서가 문의 → Message 하나라 W 가 커밋하면 A 는 `illegal_transition`, B 는 W 의 결과를
    돌려받는다 — 교착도 500 도 없고 답장 메일은 1통."""
    target, who = prime(sites)
    held = threading.Event()
    waited: list[bool] = []
    real_audit = service._audit

    def audited(action: str, inquiry: Inquiry) -> None:
        real_audit(action, inquiry)
        if action == service.AUDIT_REPLIED and inquiry.pk == target.pk and not held.is_set():
            held.set()
            every = 0.15 if connection.vendor == "mysql" else 0.01
            waited.append(wait_for(lambda: lock_waiters() >= 2, timeout=WAIT, every=every))

    monkeypatch.setattr(service, "_audit", audited)
    real_lost = service._lost

    def lost_after_the_duplicate_waits(*args: object, **kwargs: object) -> object:
        """옛 순서라면 패자는 중복 쪽이 Message 를 쥐고 문의를 기다릴 때 Message 에 닿는다."""
        every = 0.15 if connection.vendor == "mysql" else 0.01
        wait_for(lambda: lock_waiters() >= 1, timeout=WAIT, every=every)
        return real_lost(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "_lost", lost_after_the_duplicate_waits)
    verdicts: dict[str, object] = {}

    def start(name: str, key: str) -> threading.Thread:
        thread = threading.Thread(
            target=run_in,
            args=(sites, verdicts, name, lambda: reply(who, target.pk, TEXT, idempotency_key=key)),
        )
        thread.start()
        return thread

    winner = start("w", "k")
    assert held.wait(WAIT)
    others = [start("a", "j"), start("b", "k")]
    for thread in (winner, *others):
        thread.join(timeout=WAIT * 2)
    assert waited == [True]  # A 와 B 가 둘 다 W 의 잠금을 기다렸다
    assert verdicts["a"] == "illegal_transition", verdicts
    assert not any(isinstance(verdicts[n], (str, BaseException)) for n in ("w", "b")), verdicts
    with with_tenant(sites.hanbit):
        (message,) = reply_messages()  # 답장 메일 1통
        assert message.idempotency_key == reply_key(target.pk, "k")
        assert {verdicts[n].message.pk for n in ("w", "b")} == {message.pk}  # type: ignore[attr-defined]
        assert queued_message_ids() == {message.pk}
        assert Inquiry.objects.get(pk=target.pk).reply_message_id == message.pk
