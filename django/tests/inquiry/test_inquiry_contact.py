"""연락처 원문(`Inquiry.contact`, 0.9.1) — 이메일·전화 없이 자유 글 연락처만 있는 문의.

입구마다 같은 규칙: 이메일·전화·원문 중 하나 이상이면 받고(원문은 봉인해 그대로 남기고 이메일·전화로
읽히면 그 칸도 채운다), 셋 다 비면 지금처럼 거절한다. 원문은 봉인 열이라 검색·필터·정렬이 없고
reveal 은 사유가 필수이며, 이메일이 없는 문의에는 메일 답장이 거절된다.
규약: spec/modules/inquiry.md.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import UNREADABLE_MARKER, Unreadable
from sandcorp_kit.core.errors import InvalidArgs, Rejected
from sandcorp_kit.inquiry.imports import ImportedInquiry, import_record
from sandcorp_kit.inquiry.models import SCOPE_HANDLE, SCOPE_IMPORT, SCOPE_READ, Inquiry
from sandcorp_kit.inquiry.service import CONTACT_MAX, Submission, submit
from sandcorp_kit.mcp.registry import TOOLS
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Message
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.reveal import reveal
from tests.inquiry.test_inquiry_access import call, structured, toolset
from tests.inquiry_helpers import (
    BODY,
    CONTACT,
    EMAIL,
    HANBIT,
    NAME,
    Sites,
    lost_k1,
    principal,
    raw_rows,
    raw_text,
    received,
    sealed_with_k1,
)
from tests.mcp_helpers import app_mcp

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

IP = "198.51.100.9"
SUBMIT = "/kit/inquiry/submit/"
LIST = "/kit/inquiry/"
READER = ("inquiry.read", "inquiry.read_contact")
ONLY = {"name": NAME, "body": BODY, "contact": CONTACT}  # 이메일·전화 없이 원문만
BOTH_EMPTY = {"email": ["required"], "phone": ["required"]}
WHEN = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def post(data: object) -> Response:
    return Client().post(SUBMIT, data=data, content_type="application/json", headers=HANBIT)


def only(**changes: str) -> Submission:
    return Submission(**{**ONLY, **changes})


def row_of(pk: str) -> Inquiry:
    return Inquiry.objects.get(pk=pk)


@pytest.fixture
def mcp_tools() -> Iterator[None]:
    with app_mcp(), TOOLS.override({t.name: t for t in toolset().tools()}):
        yield


# --- 서비스 `submit` ---


def test_contact_only_submission_is_accepted_and_sealed(in_hanbit: Sites) -> None:
    made = received(only(), ip=IP)
    row = row_of(made.pk)
    assert (row.email, row.phone, row.contact) == ("", "", CONTACT)  # 읽히지 않으면 그대로만
    assert raw_text().count("enc1:") == 3 and CONTACT not in raw_text()  # 이름·원문·본문
    dumped = json.dumps(
        [(e.changes, e.meta) for e in AuditEvent.objects.filter(action="inquiry.submitted")],
        ensure_ascii=False,
    )
    assert "hong_gd" not in dumped  # 감사에는 원문이 없다


@pytest.mark.parametrize(
    ("text", "email", "phone"),
    [
        ("  Hong@Example.COM ", EMAIL, ""),
        ("010-1234-5678", "", "+821012345678"),
        ("+82 10 1234 5678", "", "+821012345678"),
    ],
    ids=["email", "phone_local", "phone_international"],
)
def test_contact_that_reads_as_email_or_phone_fills_that_column_and_stays(
    in_hanbit: Sites, text: str, email: str, phone: str
) -> None:
    row = row_of(received(only(contact=text), ip=IP).pk)
    assert (row.email, row.phone, row.contact) == (email, phone, text.strip())


# 0.9.0 이 이메일·전화를 필수로 조여 채택 앱의 기존 자유 글 연락처를 거절했고 0.9.1 에서 고쳤다.
# 검증기를 다시 조일 때 이 표본(가짜 값)이 먼저 통과해야 한다 — 읽히지 않아도 원문 그대로 받는다.
_LEGACY_FREE_TEXT = [
    "카톡 hong_gd",
    "평일 저녁 010-1234-5678 로 전화 주세요",
    "hong at example dot com",
    "인스타 @hong_gd / 문자 가능",
    "02-123-4567 (내선 12)",
    "연락처는 본문에 적었습니다",
    "ＨＯＮＧ＠ｅｘａｍｐｌｅ．ｃｏｍ",
]


@pytest.mark.parametrize("text", _LEGACY_FREE_TEXT, ids=range(len(_LEGACY_FREE_TEXT)))
def test_old_free_text_contacts_from_adopting_apps_are_still_accepted_as_is(
    in_hanbit: Sites, text: str
) -> None:
    row = row_of(received(only(contact=text), ip=IP).pk)
    assert row.contact == text.strip()


def test_the_given_email_or_phone_is_never_overwritten_by_the_contact(in_hanbit: Sites) -> None:
    row = row_of(received(only(email=EMAIL, contact="other@example.com"), ip=IP).pk)
    assert (row.email, row.phone, row.contact) == (EMAIL, "", "other@example.com")


def test_a_wrong_given_email_is_still_rejected_even_with_a_contact(in_hanbit: Sites) -> None:
    with pytest.raises(Rejected) as caught:
        submit(only(email="hong@"), ip=IP)
    assert caught.value.fields == {"email": ["invalid"]}


def test_nothing_in_all_three_is_rejected_as_before(in_hanbit: Sites) -> None:
    with pytest.raises(Rejected) as caught:
        submit(only(contact="   "), ip=IP)
    assert caught.value.fields == BOTH_EMPTY
    assert not raw_rows()


def test_contact_length_limit_is_checked_before_sealing(in_hanbit: Sites) -> None:
    assert received(only(contact="가" * CONTACT_MAX), ip=IP).pk
    with pytest.raises(Rejected) as caught:
        submit(only(contact="가" * (CONTACT_MAX + 1)), ip=IP)
    assert caught.value.fields == {"contact": ["too_long"]}


# --- 공개 접수 HTTP ---


def test_http_contact_only_is_received_sealed_and_listed_masked(sites: Sites) -> None:
    assert (post(ONLY).status_code, post(ONLY).json()) == (201, {"status": "received"})
    assert CONTACT not in raw_text()
    shown = sites.staff(*READER).get(LIST, headers=HANBIT).json()["items"]
    assert {item["contact"] for item in shown} == {"***"}  # 원문은 마스킹해 내보낸다
    assert CONTACT not in json.dumps(shown, ensure_ascii=False)
    (item,) = sites.staff(SCOPE_READ, name="plain").get(LIST, headers=HANBIT).json()["items"][:1]
    assert "contact" not in item  # `inquiry.read_contact` 가 없으면 칸이 빠진다


def test_http_all_three_empty_is_a_400_and_a_non_string_contact_too(sites: Sites) -> None:
    empty = post({"name": NAME, "body": BODY})
    assert (empty.status_code, empty.json()["fields"]) == (400, BOTH_EMPTY)
    wrong = post({**ONLY, "contact": 5})
    assert (wrong.status_code, wrong.json()["fields"]) == (400, {"contact": ["invalid"]})
    assert not raw_rows()


# --- 앱 이전 길 ---


def import_one(sites: Sites, **changes: Any) -> Any:
    record = ImportedInquiry(
        **{
            "external_ref": "900",
            "name": NAME,
            "body": BODY,
            "kind": "general",
            "received_at": WHEN,
            **changes,
        }
    )
    with with_tenant(sites.hanbit):
        return import_record(principal(sites.hanbit, SCOPE_IMPORT, sub="mover"), record)


def test_import_accepts_a_contact_only_row_and_rejects_an_empty_one(in_hanbit: Sites) -> None:
    got = import_one(in_hanbit, contact="010-9999-0000")
    assert got.created is True
    row = row_of(got.inquiry.pk)
    assert (row.contact, row.phone, row.email) == ("010-9999-0000", "+821099990000", "")
    with pytest.raises(Rejected) as caught:
        import_one(in_hanbit, external_ref="901")
    assert caught.value.fields == BOTH_EMPTY
    assert Inquiry.objects.count() == 1


# --- 원문 열람(reveal) ---


def test_reveal_of_the_contact_needs_a_reason_and_logs_only_the_field_name(
    in_hanbit: Sites,
) -> None:
    made = received(only(), ip=IP)
    boss = principal(in_hanbit.hanbit, "inquiry.read_contact", "privacy.reveal", sub="boss")
    for reason in ("", "  "):
        with pytest.raises(InvalidArgs):
            reveal(boss, made, ["contact"], reason=reason)
    assert not AccessLog.objects.filter(action="reveal").exists()
    assert reveal(boss, made, ["contact"], reason="회신 전화") == {"contact": CONTACT}
    (line,) = AccessLog.objects.filter(action="reveal")
    assert line.detail == {"fields": ["contact"]} and CONTACT not in repr(line.detail)


def test_an_unreadable_contact_shows_the_marker_and_keeps_the_ciphertext(sites: Sites) -> None:
    with sealed_with_k1(), with_tenant(sites.hanbit):
        made = received(only(), ip=IP)
    with lost_k1(), with_tenant(sites.hanbit):
        assert isinstance(row_of(made.pk).contact, Unreadable)
    with lost_k1():
        (item,) = sites.staff(*READER).get(LIST, headers=HANBIT).json()["items"]
    assert item["contact"] == UNREADABLE_MARKER


# --- MCP ---


def test_mcp_get_masks_the_contact_and_hides_it_without_the_contact_scope(
    sites: Sites, mcp_tools: None, mcp_entry: str
) -> None:
    with with_tenant(sites.hanbit):
        made = received(only(), ip=IP)
    got = structured(call(mcp_entry, "get_inquiry", " ".join(READER), id=made.pk))
    assert got["contact"] == "***" and CONTACT not in json.dumps(got, ensure_ascii=False)
    hidden = structured(call(mcp_entry, "get_inquiry", SCOPE_READ, id=made.pk))
    assert "contact" not in hidden


# --- 답장 ---


def test_reply_to_a_contact_only_inquiry_is_rejected_without_a_mail(
    sites: Sites, mail: FakeChannel
) -> None:
    with with_tenant(sites.hanbit):
        made = received(only(), ip=IP)
    answered = sites.staff(SCOPE_HANDLE).post(
        f"{LIST}{made.pk}/reply",
        data={"body": "안내드립니다", "idempotency_key": "k1"},
        content_type="application/json",
        headers=HANBIT,
    )
    assert (answered.status_code, answered.json()["fields"]) == (400, {"email": ["required"]})
    with with_tenant(sites.hanbit):
        assert row_of(made.pk).status == "open"
    with with_tenant(sites.hanbit):
        assert mail.sent == [] and not Message.objects.exists()
