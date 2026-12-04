"""`PhoneNumberField`·`kit_core.W201`(M0.2 ⑥ 입구 「모델·관리 입력」)."""

from __future__ import annotations

import pytest
from django import forms
from django.core.exceptions import ValidationError
from django.db import connection, models
from django.test.utils import isolate_apps

from sandcorp_kit.core.checks import phone_field_warnings
from sandcorp_kit.core.phone import PhoneNumber, PhoneNumberField, RawPhone
from tests.kit_testapp.models import Contact

pytestmark = pytest.mark.django_db


class ContactForm(forms.ModelForm):  # type: ignore[type-arg]  # 실행 시 ModelForm 은 첨자를 받지 않는다
    class Meta:
        model = Contact
        fields = ("name", "phone")


def _stored(pk: int) -> str:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT phone FROM {Contact._meta.db_table} WHERE id = %s", [pk])
        row = cursor.fetchone()
    assert row is not None
    return str(row[0])


def test_model_input_stores_canonical_and_reads_phone_number() -> None:
    contact = Contact.objects.create(name="a", phone="010-0000-1234")
    assert _stored(contact.pk) == "+821000001234"
    contact.refresh_from_db()
    assert contact.phone == PhoneNumber("01000001234", "mobile")
    assert contact.phone.formatted() == "010-0000-1234"


def test_representative_is_stored_as_tel_uri() -> None:
    contact = Contact.objects.create(name="a", phone="1588-1234")
    assert _stored(contact.pk) == "tel:15881234;phone-context=+82"
    contact.refresh_from_db()
    assert contact.phone == PhoneNumber("15881234", "representative")


def test_lookup_compares_canonical() -> None:
    Contact.objects.create(name="a", phone="010-0000-1234")
    assert Contact.objects.filter(phone="+82 10 0000 1234").count() == 1
    assert Contact.objects.filter(phone="01000001234").count() == 1


@pytest.mark.parametrize(
    "raw", ["010-123-4567", "010-0000-1111 010-0000-2222", "010 0000 1234", "abc"]
)
def test_model_validation_rejects_with_invalid_phone(raw: str) -> None:
    contact = Contact(name="a", phone=raw)
    with pytest.raises(ValidationError) as caught:
        contact.full_clean()
    assert [e.code for e in caught.value.error_dict["phone"]] == ["invalid_phone"]


def test_model_validation_accepts_canonical_and_outside_forms() -> None:
    for raw in ("+821000001234", "010.0000.1234", "+1 202 555 0123"):
        Contact(name="a", phone=raw).full_clean()


def test_form_success_saves_canonical() -> None:
    form = ContactForm(data={"name": "a", "phone": "(010)0000-1234"})
    assert form.is_valid(), form.errors
    contact = form.save()
    assert _stored(contact.pk) == "+821000001234"
    assert ContactForm(instance=contact)["phone"].value() == "010-0000-1234"


def test_form_rejects_with_invalid_phone() -> None:
    form = ContactForm(data={"name": "a", "phone": "010-0000-1234, 010-0000-5678"})
    assert not form.is_valid()
    assert form.has_error("phone", "invalid_phone")


def test_old_value_reads_as_raw_phone() -> None:
    contact = Contact.objects.create(name="a", phone="010-0000-1234")
    Contact.objects.filter(pk=contact.pk).update(phone=RawPhone("옛 값 0000-1234"))
    contact.refresh_from_db()
    assert contact.phone == RawPhone("옛 값 0000-1234")
    assert contact.phone.masked() == "*********1234"
    assert Contact.objects.filter(phone=RawPhone("옛 값 0000-1234")).count() == 1


def test_blank_stays_blank() -> None:
    contact = Contact.objects.create(name="a")
    contact.full_clean()
    contact.refresh_from_db()
    assert contact.phone == ""


def test_deconstruct_drops_defaults() -> None:
    _, path, _, kwargs = PhoneNumberField().deconstruct()
    assert (path, kwargs) == ("sandcorp_kit.core.phone.PhoneNumberField", {})
    assert PhoneNumberField(pii="").deconstruct()[3] == {"pii": ""}


@isolate_apps("tests.kit_testapp")
def test_w201_warns_pii_phone_without_phone_number_field() -> None:
    class Legacy(models.Model):  # noqa: DJ008  # 점검 대상만 있는 시험 모델
        phone = models.CharField(max_length=20)
        mobile = PhoneNumberField()
        note = models.CharField(max_length=20)

        class Meta:
            app_label = "kit_testapp"

    Legacy._meta.get_field("phone").pii = "phone"  # type: ignore[attr-defined]  # pii 표시(M13)
    warnings = phone_field_warnings([Legacy])
    assert [(w.id, w.obj) for w in warnings] == [("kit_core.W201", Legacy._meta.get_field("phone"))]


def test_w201_is_quiet_for_kit_models() -> None:
    assert phone_field_warnings([Contact]) == []
