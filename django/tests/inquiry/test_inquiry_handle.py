"""처리 표시·닫기 — 서비스 `answer`·`close`·HTTP `POST /kit/inquiry/<id>/answer`·`close`와 사건
(규약: spec/modules/inquiry.md 「처리」·spec/events.md 「문의함 사건」)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import events
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, Inquiry
from sandcorp_kit.inquiry.service import Submission, answer, close, submit
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry_helpers import (
    BODY,
    DASOM,
    EMAIL,
    HANBIT,
    INPUT,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    principal,
    received,
)

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

NAMES = ("inquiry.inquiry.received", "inquiry.inquiry.answered", "inquiry.inquiry.closed")
ENTRY = Submission(name=NAME, email=EMAIL, phone=PHONE, body=BODY)
IP = "198.51.100.7"


@pytest.fixture
def seen() -> Iterator[list[EventEnvelope]]:
    """세 사건의 구독자 하나 — 배달된 봉투를 모은다(구독 행이 있어야 Outbox 행이 생긴다)."""
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))
    got: list[EventEnvelope] = []

    def receive(envelope: EventEnvelope) -> None:
        got.append(envelope)

    for name in NAMES:
        subscriber(name, group="t.inquiry_seen")(receive)
    yield got


def staff(sites: Sites, *, sub: str = "u1") -> Principal:
    return principal(sites.hanbit, SCOPE_HANDLE, sub=sub)


def make(sites: Sites) -> Inquiry:
    with with_tenant(sites.hanbit):
        return received(ENTRY, ip=IP)


def rows(name: str) -> list[Outbox]:
    found = Outbox.objects.filter(topic=events.TOPIC).order_by("created_at", "idempotency_key")
    return [r for r in found if r.payload["envelope"]["name"] == name]


def trail(sites: Sites) -> tuple[int, int, int]:
    """(Outbox 행, 문의 감사 줄, 접속기록 줄) — 거부된 시도가 아무것도 더하지 않는지 본다."""
    with with_tenant(sites.hanbit):
        return (
            Outbox.objects.count(),
            AuditEvent.objects.filter(
                action__startswith="inquiry.", kind=AuditEvent.Kind.CHANGE
            ).count(),
            AccessLog.objects.count(),
        )


def fresh(sites: Sites, pk: str) -> Inquiry:
    with with_tenant(sites.hanbit):
        return Inquiry.objects.get(pk=pk)


# --- 서비스 ---


def test_flow_answer_then_close_writes_time_and_handler(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    created = make(sites)
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    assert (created.status, created.answered_at, created.closed_at, created.handled_by) == (
        "open",
        None,
        None,
        "",
    )
    with with_tenant(sites.hanbit):
        done = answer(who, created.pk)
    assert (done.status, done.handled_by, done.closed_at) == ("answered", "kim", None)
    assert done.answered_at is not None
    assert fresh(sites, created.pk).status == "answered"
    other = principal(sites.hanbit, SCOPE_HANDLE, sub="park")
    with with_tenant(sites.hanbit):
        closed = close(other, created.pk)
    assert closed.status == "closed"
    assert closed.closed_at is not None
    assert (closed.answered_at, closed.handled_by) == (
        done.answered_at,
        "kim",
    )  # 닫기는 그대로 둔다


def test_close_without_answering_is_allowed(sites: Sites) -> None:
    created = make(sites)
    with with_tenant(sites.hanbit):
        closed = close(staff(sites), created.pk)
    assert (closed.status, closed.answered_at, closed.handled_by) == ("closed", None, "")
    assert closed.closed_at is not None


@pytest.mark.parametrize(
    ("first", "second"),
    [("close", "answer"), ("close", "close"), ("answer", "answer")],
)
def test_edges_outside_the_table_are_conflicts_and_change_nothing(
    sites: Sites, seen: list[EventEnvelope], first: str, second: str
) -> None:
    created = make(sites)
    handle = {"answer": answer, "close": close}
    who = staff(sites)
    with with_tenant(sites.hanbit):
        handle[first](who, created.pk)
    before = fresh(sites, created.pk)
    trail_before = trail(sites)
    with pytest.raises(IllegalTransition) as caught, with_tenant(sites.hanbit):
        handle[second](who, created.pk)
    assert caught.value.extra == {"current": before.status, "edge": second}
    after = fresh(sites, created.pk)
    assert (after.status, after.answered_at, after.closed_at, after.handled_by) == (
        before.status,
        before.answered_at,
        before.closed_at,
        before.handled_by,
    )
    # 거부된 시도는 사건·감사·접속기록을 남기지 않는다
    assert trail(sites) == trail_before


def test_without_the_handle_scope_it_is_refused_and_nothing_changes(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    created = make(sites)
    before = trail(sites)
    for scopes in ((), ("inquiry.read", "inquiry.read_contact")):
        with pytest.raises(NotPermitted), with_tenant(sites.hanbit):
            answer(principal(sites.hanbit, *scopes), created.pk)
        with pytest.raises(NotPermitted), with_tenant(sites.hanbit):
            close(principal(sites.hanbit, *scopes), created.pk)
    assert fresh(sites, created.pk).status == "open"
    assert trail(sites) == before
    with with_tenant(sites.hanbit):  # 거부는 보안 기록(변경 기록이 아니다)으로 남는다
        denied = AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY, action=SCOPE_HANDLE)
        assert denied.count() == 4


def test_another_tenants_inquiry_and_a_missing_id_are_not_found(sites: Sites) -> None:
    created = make(sites)
    theirs = principal(sites.dasom, SCOPE_HANDLE)
    for edge in (answer, close):
        with pytest.raises(NotFound), with_tenant(sites.dasom):
            edge(theirs, created.pk)
        with pytest.raises(NotFound), with_tenant(sites.hanbit):
            edge(staff(sites), "01NOSUCHINQUIRY00000000000")
    assert fresh(sites, created.pk).status == "open"


def test_a_conflict_does_not_reveal_another_tenants_state(sites: Sites) -> None:
    created = make(sites)
    with with_tenant(sites.hanbit):
        close(staff(sites), created.pk)
    with pytest.raises(NotFound), with_tenant(sites.dasom):  # 닫힌 상태(Conflict)로 새지 않는다
        answer(principal(sites.dasom, SCOPE_HANDLE), created.pk)


# --- 사건·감사·접속기록 ---


def test_received_event_is_one_row_with_the_id_only(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    created = make(sites)
    (row,) = rows("inquiry.inquiry.received")
    envelope = row.payload["envelope"]
    assert envelope["payload"] == {"id": created.pk}
    assert envelope["aggregate"] == f"kit_inquiry.Inquiry:{created.pk}"
    assert envelope["tenant_id"] == sites.hanbit.pk
    assert envelope["actor"] is None  # 익명 접수


def test_public_http_submission_emits_received_and_a_honeypot_does_not(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    visitor = Client()
    trap = {**INPUT, "website": "http://spam.example"}
    assert (
        visitor.post("/kit/inquiry/submit/", INPUT, "application/json", headers=HANBIT).status_code
        == 201
    )
    assert (
        visitor.post("/kit/inquiry/submit/", trap, "application/json", headers=HANBIT).status_code
        == 201
    )
    (row,) = rows("inquiry.inquiry.received")
    with with_tenant(sites.hanbit):
        (made,) = Inquiry.objects.all()
    assert row.payload["envelope"]["payload"] == {"id": made.pk}


def test_member_submission_carries_the_actor_on_the_event(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    with with_tenant(sites.hanbit):
        received(ENTRY, ip=IP, principal=principal(sites.hanbit, sub="member-7"))
    (row,) = rows("inquiry.inquiry.received")
    assert row.payload["envelope"]["actor"]["sub"] == "member-7"


def test_no_event_for_a_honeypot_or_a_rejected_submission(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    with with_tenant(sites.hanbit):
        assert submit(Submission(name="", body="", honeypot="x"), ip=IP) is None
        with pytest.raises(Exception, match="문의 입력"):
            submit(Submission(name="", body=""), ip=IP)
    assert rows("inquiry.inquiry.received") == []


def test_answered_and_closed_events_carry_only_the_id_and_the_actor(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    created = make(sites)
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    with with_tenant(sites.hanbit):
        answer(who, created.pk)
        close(who, created.pk)
    for name in ("inquiry.inquiry.answered", "inquiry.inquiry.closed"):
        (row,) = rows(name)
        envelope = row.payload["envelope"]
        assert envelope["payload"] == {"id": created.pk}
        assert envelope["actor"]["sub"] == "kim"
        assert envelope["aggregate"] == f"kit_inquiry.Inquiry:{created.pk}"


def test_no_event_row_carries_name_contact_or_body(sites: Sites, seen: list[EventEnvelope]) -> None:
    created = make(sites)
    who = staff(sites)
    with with_tenant(sites.hanbit):
        answer(who, created.pk)
        close(who, created.pk)
    dumped = json.dumps([r.payload for r in Outbox.objects.all()], ensure_ascii=False)
    assert created.pk in dumped
    for plain in PLAIN:
        assert plain not in dumped


def test_audit_and_access_log_have_ids_only_and_one_line_per_edge(sites: Sites) -> None:
    created = make(sites)
    who = principal(sites.hanbit, SCOPE_HANDLE, sub="kim")
    with with_tenant(sites.hanbit):
        answer(who, created.pk)
        close(who, created.pk)
    with with_tenant(sites.hanbit):
        actions = list(
            AuditEvent.objects.filter(
                action__startswith="inquiry.", kind=AuditEvent.Kind.CHANGE
            ).order_by("at")
        )
        logs = list(
            AccessLog.objects.filter(action="update", target_id=created.pk).order_by("chain_seq")
        )
    assert sorted((a.action, a.target_id) for a in actions) == [
        ("inquiry.answered", created.pk),
        ("inquiry.closed", created.pk),
        ("inquiry.submitted", created.pk),
    ]
    assert [(log.user_id, log.detail) for log in logs] == [
        ("kim", {"edge": "answer"}),
        ("kim", {"edge": "close"}),
    ]  # 접속기록은 해시 사슬이라 차례가 곧 순서다
    dumped = json.dumps(
        [(a.meta, a.changes) for a in actions] + [log.detail for log in logs], ensure_ascii=False
    )
    for plain in PLAIN:
        assert plain not in dumped


def test_the_resubscribed_delivery_runs_the_effect_once(
    sites: Sites, seen: list[EventEnvelope]
) -> None:
    from sandcorp_kit.core import outbox, worker

    created = make(sites)
    with with_tenant(sites.hanbit):
        answer(staff(sites), created.pk)
    (row,) = rows("inquiry.inquiry.answered")
    handler = outbox.handler_for(events.TOPIC)
    assert handler is not None
    with with_tenant(sites.hanbit):
        handler.send(row)  # 처리 표를 커밋하고 Outbox 끝 표시는 잃었다
    worker.run_once("w1")  # 같은 행을 다시 집어도 구독자는 부르지 않는다
    answered = [e for e in seen if e.name == "inquiry.inquiry.answered"]
    assert len(answered) == 1
    assert answered[0].payload == {"id": created.pk}


# --- HTTP ---


def post(client: Client, path: str, headers: dict[str, str] = HANBIT) -> Response:
    return client.post(path, headers=headers)


def test_http_answer_then_close(sites: Sites, seen: list[EventEnvelope]) -> None:
    created = make(sites)
    kim = sites.staff(SCOPE_HANDLE, name="kim")
    got = post(kim, f"/kit/inquiry/{created.pk}/answer")
    assert got.status_code == 200
    body = got.json()
    assert (body["id"], body["status"], body["closed_at"]) == (created.pk, "answered", None)
    assert body["answered_at"] and body["handled_by"]
    assert set(body) == {"id", "status", "answered_at", "closed_at", "handled_by"}
    shut = post(kim, f"/kit/inquiry/{created.pk}/close/")  # 끝 빗금 있어도 된다
    assert (shut.status_code, shut.json()["status"]) == (200, "closed")
    assert shut.json()["closed_at"]
    names = {r.payload["envelope"]["name"] for r in Outbox.objects.filter(topic=events.TOPIC)}
    assert names == set(NAMES)


@pytest.mark.parametrize("edge", ["answer", "close"])
def test_http_closed_inquiry_is_409(sites: Sites, edge: str) -> None:
    created = make(sites)
    kim = sites.staff(SCOPE_HANDLE, name="kim")
    assert post(kim, f"/kit/inquiry/{created.pk}/close").status_code == 200
    got = post(kim, f"/kit/inquiry/{created.pk}/{edge}")
    assert got.status_code == 409
    assert got.json()["error"] == "illegal_transition"
    assert fresh(sites, created.pk).status == "closed"


@pytest.mark.parametrize("edge", ["answer", "close"])
def test_http_needs_login_and_the_handle_scope(sites: Sites, edge: str) -> None:
    created = make(sites)
    path = f"/kit/inquiry/{created.pk}/{edge}"
    assert post(Client(), path).status_code == 401
    read = sites.staff("inquiry.read", "inquiry.read_contact", name="reader")
    assert post(read, path).status_code == 403
    assert post(sites.staff("perm.manage", name="other"), path).status_code == 403
    assert fresh(sites, created.pk).status == "open"


@pytest.mark.parametrize("edge", ["answer", "close"])
def test_http_other_tenants_inquiry_and_unknown_id_are_404(sites: Sites, edge: str) -> None:
    created = make(sites)
    dasom = sites.staff(SCOPE_HANDLE, tenant=sites.dasom, name="lee")
    assert post(dasom, f"/kit/inquiry/{created.pk}/{edge}", DASOM).status_code == 404
    kim = sites.staff(SCOPE_HANDLE, name="kim")
    assert post(kim, f"/kit/inquiry/nosuch/{edge}").status_code == 404
    assert fresh(sites, created.pk).status == "open"


def test_http_only_post_and_no_personal_data_in_the_response(sites: Sites) -> None:
    created = make(sites)
    kim = sites.staff(SCOPE_HANDLE, name="kim")
    assert kim.get(f"/kit/inquiry/{created.pk}/answer", headers=HANBIT).status_code == 405
    text = post(kim, f"/kit/inquiry/{created.pk}/answer").content.decode()
    for plain in PLAIN:
        assert plain not in text


def test_http_handled_state_shows_in_the_list_and_is_filterable(sites: Sites) -> None:
    created = make(sites)
    with with_tenant(sites.hanbit):
        received(Submission(**{**INPUT, "name": "김영희"}), ip=IP)
    post(sites.staff(SCOPE_HANDLE, name="kim"), f"/kit/inquiry/{created.pk}/answer")
    reader = sites.staff("inquiry.read", name="reader")
    page = reader.get("/kit/inquiry/?filter[status]=answered", headers=HANBIT).json()
    assert [item["id"] for item in page["items"]] == [created.pk]
