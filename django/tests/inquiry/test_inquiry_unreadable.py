"""복호 실패 견딤(M13 `EncryptedField(on_failure="unreadable")`) — 문의함 봉인 열.

운영 키 묶음에서 키 하나를 빼면 목록이 500 없이 나머지는 보이고 그 칸만 표지이며, 다시 저장·직렬화
왕복(`dumpdata`→`loaddata`)에서도 암호문이 사라지지 않는다. 기본 `raise` 열은 그대로다.
"""

from __future__ import annotations

import io
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from booking.models import Student
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, models
from django.forms import modelform_factory

from sandcorp_kit.audit.record import jsonable
from sandcorp_kit.core import crypto
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import (
    UNREADABLE_MARKER,
    BlindIndexField,
    EncryptedField,
    Unreadable,
    unreadable_scope,
)
from sandcorp_kit.core.errors import NeedsHuman, NotPermitted
from sandcorp_kit.inquiry.lists import INQUIRIES
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.notify.models import WebhookEndpoint
from sandcorp_kit.privacy import keys, masking
from sandcorp_kit.privacy.reveal import reveal
from sandcorp_kit.sheets import export
from sandcorp_kit.sheets.spec import Column
from tests.inquiry_helpers import (
    BODY,
    EMAIL,
    HANBIT,
    NAME,
    PHONE,
    Sites,
    lost_k1,
    principal,
    recovered,
    sealed_with_k1,
    store,
)

pytestmark = pytest.mark.django_db

LIST = "/kit/inquiry/"
CONTACT = ("inquiry.read", "inquiry.read_contact")
SEALED = ("name", "email", "phone", "body")


def stored(pk: str) -> dict[str, str]:
    """봉인 열의 DB 바이트(복호 없이)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT " + ", ".join(SEALED) + " FROM kit_inquiry_inquiry WHERE id = %s", [pk]
        )
        row = cursor.fetchone()
    return dict(zip(SEALED, row, strict=True))


# --- 모델·필드 ---


def test_key_missing_reads_as_unreadable_and_resave_keeps_ciphertext(sites: Sites) -> None:
    pk = store(sites.hanbit)
    before = stored(pk)
    assert all(v.startswith("enc1:k1:") for v in before.values())
    with lost_k1(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        assert all(isinstance(getattr(row, n), Unreadable) for n in SEALED)
        assert row.kind == "general"  # 평문 열은 그대로 읽힌다
        assert not row.name and "k1" in repr(row.name) and BODY not in repr(row.body)
        row.save()
        row.refresh_from_db()  # 읽고 다시 저장해도 같다
        row.save(update_fields=["body"])
    assert stored(pk) == before  # 암호문 바이트가 그대로


def test_recovery_key_reads_again_and_new_value_is_sealed_normally(sites: Sites) -> None:
    pk = store(sites.hanbit)
    with recovered(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        assert (row.name, row.email, row.phone, row.body) == (NAME, EMAIL, PHONE, BODY)
    with lost_k1(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        row.body = "새 내용"  # 새 값 대입 — 쓰기 키(k2)로 정상 봉인
        row.save()
        after = stored(pk)
        assert after["body"].startswith("enc1:k2:") and after["name"].startswith("enc1:k1:")
        assert Inquiry.objects.get(pk=pk).body == "새 내용"


def test_marker_never_flows_as_the_original_text() -> None:
    value = Unreadable("enc1:k1:AAAA")
    assert str(value) == UNREADABLE_MARKER == jsonable(value)
    assert "AAAA" not in f"{value} {value!r} {value:>20}"
    with pytest.raises(TypeError):
        json.dumps({"vars": value})  # 알림 `vars`(JSON)에 들어갈 수 없다
    assert masking.mask("name", value) == UNREADABLE_MARKER  # 마스킹도 원문 규칙을 타지 않는다
    assert masking.looks_masked(UNREADABLE_MARKER)  # 가져오기가 표지를 값으로 받지 않는다
    assert masking.scrub({"name": value}, {"name": "name"}) == {"name": "***"}


def test_default_raise_column_is_unchanged(sites: Sites) -> None:
    """웹훅 비밀처럼 닫혀야 하는 열 — 기본 `raise`."""
    secret = WebhookEndpoint._meta.get_field("secret")
    assert isinstance(secret, EncryptedField) and secret.on_failure == "raise"
    with sealed_with_k1(), with_tenant(sites.hanbit):
        student = Student.objects.create(name="가", guardian_phone="010-9999-0000")
        token = crypto.seal("x", "booking.student.guardian_phone")
    with lost_k1(), with_tenant(sites.hanbit):
        with pytest.raises(crypto.DecryptionFailed):
            Student.objects.get(pk=student.pk)
        field = Student._meta.get_field("guardian_phone")
        assert isinstance(field, EncryptedField)
        with pytest.raises(crypto.DecryptionFailed):  # 역직렬화도 그대로 오류
            field.to_python(token)


def test_blind_index_pair_is_left_alone_when_source_is_unreadable() -> None:
    class Pair(models.Model):  # noqa: DJ008 — 짝 규칙만 읽는 임시 모델
        secret = EncryptedField(blank=True, default="", on_failure="unreadable")
        secret_idx = BlindIndexField("secret")

        class Meta:
            app_label = "booking"

    try:
        item = Pair(secret=Unreadable("enc1:k1:AAAA"), secret_idx="i1:abc")
        index = Pair._meta.get_field("secret_idx")
        assert isinstance(index, BlindIndexField)
        assert index.pre_save(item, False) == "i1:abc"  # 다시 계산하지 않고 저장값을 둔다
        item.secret = "새 값"  # 새 값을 대입하면 다시 계산한다
        assert index.pre_save(item, False) != "i1:abc"
    finally:
        apps.all_models["booking"].pop("pair", None)


def test_unreadable_is_logged_once_per_scope_with_key_and_row_ids_only(
    sites: Sites, caplog: pytest.LogCaptureFixture
) -> None:
    pk = store(sites.hanbit)
    with lost_k1(), with_tenant(sites.hanbit), caplog.at_level(logging.WARNING):
        with unreadable_scope():
            for _ in range(3):
                list(Inquiry.objects.all())
                Inquiry.objects.get(pk=pk)
        records = [r for r in caplog.records if "복호 실패" in r.getMessage()]
    assert len(records) == 4  # 열마다 한 줄, 같은 행은 요청 안에서 한 번
    text = " ".join(r.getMessage() for r in records)
    assert pk in text and "k1" in text and BODY not in text and "enc1:" not in text


# --- 직렬화 왕복 ---


def test_dumpdata_loaddata_roundtrip_without_keys_keeps_ciphertext(
    sites: Sites, tmp_path: Path
) -> None:
    pk = store(sites.hanbit)
    before = stored(pk)
    out = io.StringIO()
    with lost_k1(), with_tenant(sites.hanbit):  # 키 없는 상태의 dumpdata
        call_command("dumpdata", "kit_inquiry.inquiry", stdout=out, format="json")
        dumped = out.getvalue()
    assert UNREADABLE_MARKER not in dumped and BODY not in dumped
    fields = json.loads(dumped)[0]["fields"]
    assert [fields[n] for n in SEALED] == [before[n] for n in SEALED]  # 암호문 그대로

    with lost_k1(), with_tenant(sites.hanbit):  # 키 없는 상태의 loaddata — to_python 이 오류 없다
        Inquiry.objects.filter(pk=pk).delete()
        assert Inquiry.objects.filter(pk=pk).count() == 0
        fixture = tmp_path / "inquiry.json"
        fixture.write_text(dumped, encoding="utf-8")
        call_command("loaddata", str(fixture), verbosity=0)
        assert stored(pk) == before
    with recovered(), with_tenant(sites.hanbit):  # 키 복구 뒤 원문 복호
        row = Inquiry.objects.get(pk=pk)
        assert (row.name, row.email, row.phone, row.body) == (NAME, EMAIL, PHONE, BODY)


def test_to_python_and_value_to_string_keep_the_original_envelope(sites: Sites) -> None:
    pk = store(sites.hanbit)
    token = stored(pk)["body"]
    field = Inquiry._meta.get_field("body")
    assert isinstance(field, EncryptedField)
    with lost_k1():
        value = field.to_python(token)
        assert isinstance(value, Unreadable) and value.raw == token
        assert field.to_python(value) is value
        row = Inquiry(body=value)  # type: ignore[misc]
        assert field.value_to_string(row) == token
        assert field.get_prep_value(value) == token


# --- 입구: HTTP 목록 ---


def test_http_list_shows_marker_on_the_lost_columns_only(sites: Sites) -> None:
    pk = store(sites.hanbit)
    staff = sites.staff(*CONTACT)
    with lost_k1():
        shown = staff.get(LIST, headers=HANBIT)
        assert shown.status_code == 200  # 500 이 아니다
        (item,) = shown.json()["items"]
        assert item["id"] == pk and item["kind"] == "general" and item["status"] == "open"
        assert [item[n] for n in SEALED] == [UNREADABLE_MARKER] * 4
        text = json.dumps(shown.json(), ensure_ascii=False)  # 응답의 `\\uXXXX` 를 풀고 찾는다
        assert "enc1:" not in text and BODY not in text
    with recovered():  # 복구 키를 적재하면 다시 마스킹된 값으로 읽힌다
        (item,) = staff.get(LIST, headers=HANBIT).json()["items"]
        assert item["name"] == "홍*동" and item["body"] == "***"


def test_http_list_refuses_without_the_scope_even_with_a_lost_key(sites: Sites) -> None:
    store(sites.hanbit)
    with lost_k1():
        assert sites.staff(name="nobody").get(LIST, headers=HANBIT).status_code == 403


def test_one_lost_key_leaves_other_rows_readable(sites: Sites) -> None:
    store(sites.hanbit)
    with lost_k1(), with_tenant(sites.hanbit):
        Inquiry.objects.create(
            name="김영희",
            body="다른 문의",
            kind="general",
            received_at=datetime(2026, 12, 5, 10, 0, tzinfo=UTC),
        )
    with lost_k1():
        items = sites.staff(*CONTACT).get(LIST, headers=HANBIT).json()["items"]
    by_name = {item["name"]: item for item in items}
    assert (
        by_name["김*희"]["body"] == "***"
        and by_name[UNREADABLE_MARKER]["body"] == UNREADABLE_MARKER
    )


# --- 입구: 목록 정의(MCP·감사)·내보내기 ---


def test_list_spec_keyset_path_marks_unreadable(sites: Sites) -> None:
    """MCP 목록 도구가 쓰는 `run_keyset`."""
    pk = store(sites.hanbit)
    who = principal(sites.hanbit, *CONTACT)
    with lost_k1(), with_tenant(sites.hanbit):
        page = INQUIRIES.run_keyset(who, {}, cursor=None, limit=10)
    (item,) = page["items"]
    assert item["id"] == pk and [item[n] for n in SEALED] == [UNREADABLE_MARKER] * 4


def test_export_rows_carry_the_marker_not_ciphertext(sites: Sites) -> None:
    store(sites.hanbit)
    columns = [Column("본문", "body"), Column("종류", "kind")]
    with lost_k1(), with_tenant(sites.hanbit):
        rows = list(export._rows(Inquiry.objects.all(), columns))
    assert rows == [(UNREADABLE_MARKER, "general")]


# --- 입구: reveal ---


def test_reveal_needs_human_for_unreadable_and_denies_without_scope(sites: Sites) -> None:
    pk = store(sites.hanbit)
    admin = principal(sites.hanbit, "inquiry.read_contact", "privacy.reveal")
    with lost_k1(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        with pytest.raises(NeedsHuman) as error:
            reveal(admin, row, ["body", "name"], reason="확인")
        assert "k1" in str(error.value) and BODY not in str(error.value)
        with pytest.raises(NotPermitted):
            reveal(replace(admin, scopes=frozenset({"inquiry.read_contact"})), row, ["body"])
    with recovered(), with_tenant(sites.hanbit):  # 복구 뒤에는 원문
        row = Inquiry.objects.get(pk=pk)
        assert reveal(admin, row, ["body"], reason="확인") == {"body": BODY}


# --- 입구: 폼(admin 이 쓰는 ModelForm 길) ---


def test_form_never_shows_marker_and_blank_submit_keeps_the_ciphertext(sites: Sites) -> None:
    pk = store(sites.hanbit)
    before = stored(pk)
    form_class = modelform_factory(Inquiry, fields=["name", "body", "kind"])
    with lost_k1(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        shown = form_class(instance=row)
        html = str(shown["body"])
        assert UNREADABLE_MARKER not in html and "enc1:" not in html
        sent = form_class({"name": "", "body": "", "kind": "general"}, instance=row, prefix=None)
        assert sent.is_valid(), sent.errors
        assert not sent.has_changed()
        sent.save()
    assert stored(pk) == before  # 빈 칸 제출이 암호문을 지우지 않는다

    with lost_k1(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        edited = form_class({"name": "", "body": "고친 내용", "kind": "general"}, instance=row)
        assert edited.is_valid()
        edited.save()
        after = stored(pk)
        assert after["body"].startswith("enc1:k2:") and after["name"] == before["name"]
        assert Inquiry.objects.get(pk=pk).body == "고친 내용"


# --- 키 운영 ---


def test_rotate_skips_unreadable_values_and_reports_the_count(sites: Sites) -> None:
    pk = store(sites.hanbit)
    before = stored(pk)
    with lost_k1():
        run = keys.rotate()
        assert (run.status, run.done, run.total) == ("failed", 0, 4)  # 건너뛰고 건수를 보고
        assert stored(pk) == before
        out = io.StringIO()
        with pytest.raises(CommandError):
            call_command("kit_privacy", "rotate", stdout=out)
        assert "건너뜀 4건" in out.getvalue()
    with recovered():  # 복구 키를 적재한 뒤 다시 돌린다
        assert keys.rotate().status == "done"
    assert all(v.startswith("enc1:k2:") for v in stored(pk).values())


MANGLED = "enc1:old:AAAA!AAAA"  # 봉투 접두어는 있으나 형식이 손상된 값


def test_a_mangled_envelope_is_unreadable_not_plain_text(
    sites: Sites, caplog: pytest.LogCaptureFixture
) -> None:
    """형식이 손상된 `enc1:` 값은 평문이 아니다 — 읽으면 `Unreadable`(원본 보존), rotate 는 실패로
    세고 그대로 두며, reveal 은 `NeedsHuman`. 손상된 조각은 로그·오류에 실리지 않는다."""
    pk = store(sites.hanbit)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE kit_inquiry_inquiry SET body = %s WHERE id = %s", [MANGLED, pk])
    with recovered(), with_tenant(sites.hanbit):
        row = Inquiry.objects.get(pk=pk)
        assert row.body == Unreadable(MANGLED) and not row.body
        boss = principal(sites.hanbit, "inquiry.read_contact", "privacy.reveal")
        with pytest.raises(NeedsHuman) as refused:
            reveal(boss, row, ["body"], reason="확인")
        assert "AAAA" not in str(refused.value) and "old" not in str(refused.value)
    with recovered():
        run = keys.rotate()
    assert (run.status, run.done, run.total) == ("failed", 3, 4)  # 손상 값만 실패로 세고 건너뛴다
    assert stored(pk)["body"] == MANGLED  # 원본 그대로
    assert "AAAA" not in caplog.text and "old" not in caplog.text


def test_reindex_on_a_raise_column_is_unchanged(sites: Sites) -> None:
    with sealed_with_k1(), with_tenant(sites.hanbit):
        Student.objects.create(name="가", guardian_phone="010-9999-0000")
    with lost_k1(), pytest.raises(crypto.DecryptionFailed):
        keys.reindex()
