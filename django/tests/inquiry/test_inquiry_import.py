"""앱 이전 가져오기 `import_record`(규약: spec/modules/inquiry.md 「앱 이전 길」) — 봉인·멱등·
이력 그대로·사건/알림 0·스코프·검사 항목마다 그 행만 거부·옛 행도 목록·열람 기록·보관 규칙."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.conf import LazySettings
from django.db import IntegrityError, transaction

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import events
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted, Rejected
from sandcorp_kit.core.events import EventEnvelope, subscriber
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.inquiry import lists
from sandcorp_kit.inquiry import retention as inquiry_retention
from sandcorp_kit.inquiry.imports import AUDIT_IMPORTED, Imported, ImportedInquiry, import_record
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_IMPORT, Inquiry, SubmitAttempt
from sandcorp_kit.inquiry.service import Submission, answer, close
from sandcorp_kit.notify.models import Message
from sandcorp_kit.privacy import access, retention
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry.conftest import ALERT_TEMPLATE, STAFF_TO
from tests.inquiry_helpers import (
    BODY,
    EMAIL,
    NAME,
    PHONE,
    PLAIN,
    Sites,
    inquiry_settings,
    principal,
    raw_text,
    received,
)

pytestmark = pytest.mark.django_db

WHEN = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
LATER = WHEN + timedelta(hours=2)
TODAY = datetime(2026, 12, 5, 3, 0, tzinfo=UTC)
OLD = TODAY - timedelta(days=430)

RECORD = ImportedInquiry(
    external_ref="101",
    name=NAME,
    email=EMAIL,
    phone=PHONE,
    body=BODY,
    kind="general",
    received_at=WHEN,
)


def run(sites: Sites, record: ImportedInquiry = RECORD) -> Imported:
    with with_tenant(sites.hanbit):
        return import_record(principal(sites.hanbit, SCOPE_IMPORT, sub="mover"), record)


def trail(sites: Sites) -> tuple[int, int, int]:
    with with_tenant(sites.hanbit):
        return (
            AuditEvent.objects.filter(kind=AuditEvent.Kind.CHANGE).count(),
            AccessLog.objects.count(),
            Inquiry.objects.count(),
        )


@pytest.fixture
def seen() -> Iterator[list[EventEnvelope]]:
    """문의 사건 셋의 구독자 — 구독 행이 있어야 사건마다 Outbox 행이 생긴다."""
    for_this_test(events.SUBSCRIBERS.override({}, clear=True))
    got: list[EventEnvelope] = []

    def receive(envelope: EventEnvelope) -> None:
        got.append(envelope)

    for name in ("inquiry.inquiry.received", "inquiry.inquiry.answered", "inquiry.inquiry.closed"):
        subscriber(name, group="t.inquiry_import")(receive)
    yield got


# --- 저장 ---


def test_the_old_row_is_sealed_in_every_column_and_keeps_its_history(in_hanbit: Sites) -> None:
    done = ImportedInquiry(
        external_ref="7",
        name=NAME,
        email=EMAIL,
        phone=PHONE,
        body=BODY,
        kind="general",
        received_at=WHEN,
        status="answered",
        answered_at=LATER,
    )
    got = run(in_hanbit, done)
    assert got.created is True
    row = Inquiry.objects.get(pk=got.inquiry.pk)
    assert (row.status, row.kind, row.received_at, row.answered_at, row.closed_at) == (
        "answered",
        "general",
        WHEN,
        LATER,
        None,
    )
    assert (row.name, row.email, row.phone, row.body) == (NAME, EMAIL, "+821012345678", BODY)
    assert (row.external_ref, row.submitter_sub, row.handled_by) == ("7", "", "")
    dumped = raw_text()
    assert [p for p in PLAIN if p in dumped] == []  # 평문이 새 표 어느 열에도 없다
    assert dumped.count("enc1:") == 4  # 이름·이메일·전화·본문 모두 암호문


def test_the_three_states_are_kept_as_given(in_hanbit: Sites) -> None:
    shapes: dict[str, dict[str, Any]] = {
        "open": {},
        "answered": {"answered_at": LATER},
        "closed": {"closed_at": LATER},  # 처리 없이 닫은 문의(스팸·중복)
    }
    for index, (status, times) in enumerate(shapes.items()):
        record = dataclasses.replace(RECORD, external_ref=str(index), status=status, **times)
        run(in_hanbit, record)
    both = dataclasses.replace(
        RECORD, external_ref="both", status="closed", answered_at=LATER, closed_at=LATER
    )
    run(in_hanbit, both)
    rows = {r.external_ref: r for r in Inquiry.objects.all()}
    assert {k: (r.status, r.answered_at, r.closed_at) for k, r in rows.items()} == {
        "0": ("open", None, None),
        "1": ("answered", LATER, None),
        "2": ("closed", None, LATER),
        "both": ("closed", LATER, LATER),
    }


def test_running_twice_leaves_one_row_and_writes_nothing_the_second_time(
    in_hanbit: Sites,
) -> None:
    first = run(in_hanbit)
    after_first = trail(in_hanbit)
    second = run(in_hanbit)
    assert (first.created, second.created) == (True, False)
    assert second.inquiry.pk == first.inquiry.pk
    assert trail(in_hanbit) == after_first  # 건너뛴 행은 감사·접속기록·행이 없다
    assert Inquiry.objects.count() == 1


def test_a_skipped_row_keeps_what_was_stored_even_if_the_old_row_changed(
    in_hanbit: Sites,
) -> None:
    run(in_hanbit)
    run(in_hanbit, dataclasses.replace(RECORD, body="다른 본문", name="다른이"))
    only = Inquiry.objects.get()
    assert (only.name, only.body) == (NAME, BODY)


# --- 사건·알림·한도 0, 감사·접속기록 ---


def test_no_event_notification_or_attempt_but_an_audit_and_an_import_line(
    settings: LazySettings, sites: Sites, seen: list[EventEnvelope]
) -> None:
    notify = {"TEMPLATE": ALERT_TEMPLATE, "TO": list(STAFF_TO)}
    settings.SANDCORP_KIT = inquiry_settings(limit={"ALLOW_ATOMIC": True, "MAX": 1}, NOTIFY=notify)
    outbox = Outbox.objects.count()
    for ref in ("1", "2", "3"):  # 한도 1 이어도 걸리지 않는다
        run(sites, dataclasses.replace(RECORD, external_ref=ref))
    assert seen == []
    assert Outbox.objects.count() == outbox
    with with_tenant(sites.hanbit):
        assert Message.objects.count() == 0
        assert SubmitAttempt.objects.count() == 0
        audits = AuditEvent.objects.filter(kind=AuditEvent.Kind.CHANGE, action=AUDIT_IMPORTED)
        assert audits.count() == 3
        assert all(a.meta == {"kind": "general"} and a.changes == {} for a in audits)
        lines = list(AccessLog.objects.filter(action="import"))
        assert [(line.count, line.target_type) for line in lines] == [(1, Inquiry._meta.label)] * 3
        assert {line.user_id for line in lines} == {"mover"}
        assert not any(p in str(line.detail) + line.target_id for line in lines for p in PLAIN)
        assert not any(p in str(a.meta) + str(a.changes) for a in audits for p in PLAIN)


# --- 권한 ---


@pytest.mark.parametrize("scopes", [(), (SCOPE_HANDLE, "inquiry.read", "inquiry.read_contact")])
def test_without_the_import_scope_it_is_refused_and_nothing_is_written(
    sites: Sites, scopes: tuple[str, ...]
) -> None:
    before = trail(sites)
    with pytest.raises(NotPermitted), with_tenant(sites.hanbit):
        import_record(principal(sites.hanbit, *scopes), RECORD)
    assert trail(sites) == before
    with with_tenant(sites.hanbit):  # 거부는 보안 기록으로 남는다
        denied = AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY, action=SCOPE_IMPORT)
        assert denied.count() == 1


def test_a_refused_scope_is_checked_before_the_values(sites: Sites) -> None:
    broken = dataclasses.replace(RECORD, body="")
    with pytest.raises(NotPermitted), with_tenant(sites.hanbit):
        import_record(principal(sites.hanbit), broken)  # 값이 틀려도 권한 오류가 먼저다


# --- 가져오기 검사: 그 행만 Rejected, 보정·저장 없음 ---

FUTURE: dict[str, object] = {"received_at": now() + timedelta(hours=1)}
BAD: list[tuple[str, dict[str, object], str, str]] = [
    ("unknown kind", {"kind": "gossip"}, "kind", "invalid"),
    ("empty kind", {"kind": ""}, "kind", "invalid"),
    ("bad email", {"email": "not-an-email"}, "email", "invalid"),
    ("bad phone", {"phone": "12"}, "phone", "invalid"),
    ("empty body", {"body": "   "}, "body", "required"),
    ("long body", {"body": "가" * 4001}, "body", "too_long"),
    ("no name", {"name": ""}, "name", "required"),
    ("no contact", {"email": "", "phone": ""}, "email", "required"),
    ("no ref", {"external_ref": " "}, "external_ref", "required"),
    ("long ref", {"external_ref": "9" * 192}, "external_ref", "too_long"),
    ("future received", FUTURE, "received_at", "future"),
    ("naive received", {"received_at": datetime(2026, 11, 20, 9, 0)}, "received_at", "invalid"),
    ("unknown status", {"status": "pending"}, "status", "invalid"),
    (
        "answered without time",
        {"status": "answered"},
        "answered_at",
        "required",
    ),
    (
        "answered with closed",
        {"status": "answered", "answered_at": LATER, "closed_at": LATER},
        "closed_at",
        "not_allowed",
    ),
    (
        "closed before received",
        {"status": "closed", "closed_at": WHEN - timedelta(seconds=1)},
        "closed_at",
        "before_received",
    ),
    (
        "answered before received",
        {"status": "answered", "answered_at": WHEN - timedelta(days=1)},
        "answered_at",
        "before_received",
    ),
    (
        "closed before answered",
        {"status": "closed", "answered_at": LATER, "closed_at": WHEN + timedelta(hours=1)},
        "closed_at",
        "before_answered",
    ),
    ("closed without time", {"status": "closed"}, "closed_at", "required"),
    ("open with answered_at", {"answered_at": LATER}, "answered_at", "not_allowed"),
    ("open with closed_at", {"closed_at": LATER}, "closed_at", "not_allowed"),
]


@pytest.mark.parametrize(
    ("changes", "field", "code"), [b[1:] for b in BAD], ids=[b[0] for b in BAD]
)
def test_each_check_rejects_only_that_row_without_fixing_or_saving(
    in_hanbit: Sites, changes: dict[str, object], field: str, code: str
) -> None:
    good = [dataclasses.replace(RECORD, external_ref=ref) for ref in ("a", "b")]
    bad = dataclasses.replace(RECORD, **{"external_ref": "bad", **changes})  # type: ignore[arg-type]
    results: list[object] = []
    for record in (good[0], bad, good[1]):  # 호출한 쪽이 사유를 모으고 나머지를 계속한다
        try:
            results.append(run(in_hanbit, record).created)
        except Rejected as error:
            results.append(error.fields)
    assert results[0] is True
    assert results[2] is True
    rejected = results[1]
    assert isinstance(rejected, dict)
    assert rejected.get(field) == [code]
    assert set(Inquiry.objects.values_list("external_ref", flat=True)) == {"a", "b"}
    with with_tenant(in_hanbit.hanbit):
        assert AuditEvent.objects.filter(action=AUDIT_IMPORTED).count() == 2
        assert AccessLog.objects.filter(action="import").count() == 2


def test_the_edge_of_the_future_window_is_five_minutes(in_hanbit: Sites) -> None:
    ok = dataclasses.replace(RECORD, external_ref="ok", received_at=now() + timedelta(minutes=4))
    run(in_hanbit, ok)
    late = dataclasses.replace(
        RECORD, external_ref="late", received_at=now() + timedelta(minutes=6)
    )
    with pytest.raises(Rejected) as caught:
        run(in_hanbit, late)
    assert caught.value.fields == {"received_at": ["future"]}


def test_every_wrong_field_of_one_row_is_reported_together(in_hanbit: Sites) -> None:
    bad = dataclasses.replace(
        RECORD, kind="gossip", email="x", body="", status="answered", answered_at=None
    )
    with pytest.raises(Rejected) as caught:
        run(in_hanbit, bad)
    assert caught.value.fields == {
        "kind": ["invalid"],
        "email": ["invalid"],
        "body": ["required"],
        "answered_at": ["required"],
    }


def test_values_are_normalized_like_a_submission_but_never_cut(in_hanbit: Sites) -> None:
    messy = dataclasses.replace(
        RECORD, name="  홍길동 ", email=" Hong@Example.COM ", phone="010 1234 5678", body=" 글 "
    )
    row = run(in_hanbit, messy).inquiry
    assert (row.name, row.email, row.phone, row.body) == (
        "홍길동",
        "hong@example.com",
        "+821012345678",
        "글",
    )


# --- 유일 제약·테넌트 ---


def test_the_ref_is_unique_per_tenant_and_the_database_enforces_it(sites: Sites) -> None:
    run(sites)
    other = principal(sites.dasom, SCOPE_IMPORT)
    with with_tenant(sites.dasom):  # 같은 옛 행 번호도 다른 테넌트에서는 다른 행이다
        assert import_record(other, RECORD).created is True
    with with_tenant(sites.hanbit):
        assert Inquiry.objects.count() == 1
        with pytest.raises(IntegrityError), transaction.atomic():
            Inquiry.objects.create(kind="general", received_at=WHEN, external_ref="101")
    with with_tenant(sites.dasom):
        assert Inquiry.objects.count() == 1


def test_received_inquiries_have_no_ref_and_do_not_collide(in_hanbit: Sites) -> None:
    for _ in range(2):  # null 은 서로 다르다
        received(Submission(name=NAME, email=EMAIL, body=BODY), ip="198.51.100.7")
    run(in_hanbit)
    refs = list(Inquiry.objects.values_list("external_ref", flat=True))
    assert sorted(refs, key=str) == ["101", None, None]


# --- 옮긴 행도 목록·열람 기록·보관 규칙을 똑같이 지난다 ---


def test_an_imported_row_is_listed_masked_and_logged_like_any_other(in_hanbit: Sites) -> None:
    run(in_hanbit)
    who = principal(in_hanbit.hanbit, "inquiry.read", "inquiry.read_contact", sub="kim")
    page = lists.run(who, {})
    (item,) = page["items"]  # type: ignore[typeddict-item]
    assert {k: item[k] for k in ("name", "email", "phone", "body")} == {
        "name": "홍*동",
        "email": "ho***@example.com",
        "phone": "010-****-5678",
        "body": "***",
    }
    assert (item["status"], item["kind"], item["reply_status"]) == ("open", "general", "none")
    assert "external_ref" not in item  # 옛 행 번호는 목록에 나가지 않는다
    (line,) = AccessLog.objects.filter(action="view")
    assert (line.count, line.user_id) == (1, "kim")
    # 봉인 열은 검색·필터에 없다
    assert lists.run(who, {"filter[status]": "open"})["items"]  # type: ignore[typeddict-item]


def test_an_imported_row_follows_the_transition_table_afterwards(in_hanbit: Sites) -> None:
    done = dataclasses.replace(RECORD, status="closed", closed_at=LATER)
    row = run(in_hanbit, done).inquiry
    handler = principal(in_hanbit.hanbit, SCOPE_HANDLE, sub="kim")
    with pytest.raises(IllegalTransition):  # 닫힌 행은 끝 상태 — 이전했어도 되살릴 수 없다
        answer(handler, row.pk)
    open_row = run(in_hanbit, dataclasses.replace(RECORD, external_ref="o")).inquiry
    assert close(handler, open_row.pk).status == "closed"


def test_an_old_imported_row_is_purged_by_the_retention_policy(in_hanbit: Sites) -> None:
    old = dataclasses.replace(RECORD, external_ref="old", received_at=OLD)
    fresh = dataclasses.replace(RECORD, external_ref="fresh", received_at=TODAY - timedelta(days=3))
    run(in_hanbit, old)
    run(in_hanbit, fresh)
    assert retention.run_policy(inquiry_retention.policy(), TODAY) == 1
    assert list(Inquiry.objects.values_list("external_ref", flat=True)) == ["fresh"]


def test_the_chain_stays_intact_after_importing(in_hanbit: Sites) -> None:
    for ref in ("1", "2"):
        run(in_hanbit, dataclasses.replace(RECORD, external_ref=ref))
    assert access.verify() == (2, None)
