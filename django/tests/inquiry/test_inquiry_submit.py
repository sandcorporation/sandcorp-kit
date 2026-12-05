"""접수 서비스 — 검증·봉인 저장·감사. HTTP 입구는 `test_inquiry_entrances.py`."""

from __future__ import annotations

import json

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.service import Submission, submit
from tests.inquiry_helpers import (
    BODY,
    EMAIL,
    INPUT,
    NAME,
    PLAIN,
    Sites,
    inquiry_settings,
    principal,
    raw_rows,
    raw_text,
    received,
)

pytestmark = pytest.mark.django_db

IP = "203.0.113.7"


def entry(**changes: str) -> Submission:
    return Submission(**{**INPUT, **changes})


def test_submit_seals_every_personal_column(in_hanbit: Sites) -> None:
    made = received(entry(), ip=IP)
    assert (made.status, made.kind, made.submitter_sub) == ("open", "general", "")
    (row,) = raw_rows()
    sealed = [v for v in row if isinstance(v, str) and v.startswith("enc1:")]
    assert len(sealed) == 4  # 이름·이메일·전화·본문
    text = raw_text()
    assert not [p for p in PLAIN if p in text]  # 평문이 어느 열에도 없다
    again = Inquiry.objects.get(pk=made.pk)  # 읽을 때는 풀린다
    assert (again.name, again.email, again.phone, again.body) == (
        NAME,
        EMAIL,
        "+821012345678",
        BODY,
    )


def test_member_submission_keeps_the_subject(in_hanbit: Sites) -> None:
    who = principal(in_hanbit.hanbit, sub="member-7")
    assert received(entry(), ip=IP, principal=who).submitter_sub == "member-7"


def test_audit_row_has_no_personal_data(in_hanbit: Sites) -> None:
    made = received(entry(), ip=IP)
    event = AuditEvent.objects.get(action="inquiry.submitted")
    assert (event.target_type, event.target_id) == ("inquiry", made.pk)
    dumped = json.dumps([event.changes, event.meta], ensure_ascii=False)
    assert not [p for p in PLAIN if p in dumped]


def test_email_is_lowercased_and_phone_is_canonical(in_hanbit: Sites) -> None:
    made = received(entry(email="  Hong@Example.COM "), ip=IP)
    assert (made.email, made.phone) == (EMAIL, "+821012345678")


def test_one_contact_is_enough(in_hanbit: Sites) -> None:
    assert received(entry(phone=""), ip=IP).phone == ""
    assert received(entry(email=""), ip=IP).email == ""


BAD = [
    ("name_empty", {"name": "  "}, {"name": ["required"]}),
    ("name_long", {"name": "가" * 101}, {"name": ["too_long"]}),
    (
        "no_contact",
        {"email": "", "phone": ""},
        {"email": ["required"], "phone": ["required"]},
    ),
    ("email_form", {"email": "hong@"}, {"email": ["invalid"]}),
    ("phone_form", {"phone": "12"}, {"phone": ["invalid"]}),
    ("body_empty", {"body": ""}, {"body": ["required"]}),
    ("body_long", {"body": "가" * 4001}, {"body": ["too_long"]}),
    ("kind_unknown", {"kind": "refund"}, {"kind": ["invalid"]}),
]


@pytest.mark.parametrize(
    ("changes", "fields"), [(c, f) for _, c, f in BAD], ids=[n for n, *_ in BAD]
)
def test_bad_input_is_rejected_and_nothing_is_stored(
    in_hanbit: Sites,
    changes: dict[str, str],
    fields: dict[str, list[str]],
) -> None:
    with pytest.raises(Rejected) as caught:
        submit(entry(**changes), ip=IP)
    assert caught.value.fields == fields
    assert not raw_rows() and not AuditEvent.objects.filter(action="inquiry.submitted").exists()


def test_every_bad_field_is_reported_at_once(in_hanbit: Sites) -> None:
    with pytest.raises(Rejected) as caught:
        submit(Submission(name="", body="", kind="x"), ip=IP)
    assert set(caught.value.fields) == {"name", "email", "phone", "body", "kind"}


def test_body_length_is_checked_on_the_plain_text_before_sealing(in_hanbit: Sites) -> None:
    assert received(entry(body="가" * 4000), ip=IP).pk  # 봉인하면 열이 이보다 길다
    with override_settings(SANDCORP_KIT=inquiry_settings(BODY_MAX=10)):
        assert received(entry(body="가" * 10), ip=IP).pk
        with pytest.raises(Rejected):
            submit(entry(body="가" * 11), ip=IP)


def test_kinds_come_from_the_setting(in_hanbit: Sites) -> None:
    with override_settings(SANDCORP_KIT=inquiry_settings(KINDS=["course", "etc"])):
        assert received(entry(kind=""), ip=IP).kind == "course"  # 비면 첫째
        assert received(entry(kind="etc"), ip=IP).kind == "etc"
        with pytest.raises(Rejected):
            submit(entry(kind="general"), ip=IP)


def test_rows_stay_in_their_tenant(in_hanbit: Sites) -> None:
    submit(entry(), ip=IP)
    with with_tenant(in_hanbit.dasom):
        assert not Inquiry.objects.exists()
        submit(entry(name="다른 사람"), ip=IP)
        assert Inquiry.objects.count() == 1
    assert Inquiry.objects.count() == 1


def test_system_check_passes_with_the_required_apps() -> None:
    assert [m for m in run_checks() if (m.id or "").startswith("kit_inquiry")] == []


def test_a_body_that_looks_like_a_sealed_value_is_stored_as_plain_text(
    in_hanbit: Sites, caplog: pytest.LogCaptureFixture
) -> None:
    """`enc1:` 로 시작하는 평문은 암호문으로 오인되지 않는다 — 접수되고 같은 글로 읽히고 안 샌다."""
    shaped = "enc1:x@y:secret-looking-part"
    with caplog.at_level("DEBUG"):
        made = received(entry(body=shaped), ip=IP)
        loaded = Inquiry.objects.get(pk=made.pk)
    assert loaded.body == shaped
    assert "secret-looking-part" not in caplog.text and "x@y" not in caplog.text
    assert shaped not in raw_text()  # 저장된 것은 그 글의 봉인이지 그 글이 아니다
