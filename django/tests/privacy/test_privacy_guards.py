"""봉인한 열의 가드 — 목록 선언·시스템 점검·라이브러리 없음·웹훅 비밀·원장 자리."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from booking.models import Student
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, models
from django.test import override_settings

from sandcorp_kit.core import checks as core_checks
from sandcorp_kit.core import crypto
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import BlindIndexField, EncryptedField
from sandcorp_kit.core.errors import FeatureUnavailable
from sandcorp_kit.core.ext import boundary
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify.models import WebhookEndpoint
from sandcorp_kit.privacy import checks as privacy_checks
from sandcorp_kit.privacy import keys, retention


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    made = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(made):
        yield made


def test_list_spec_refuses_sort_on_a_sealed_column() -> None:
    with pytest.raises(ImproperlyConfigured):
        ListSpec(Student, fields=["name"], sorts=["guardian_phone"])
    with pytest.raises(ImproperlyConfigured):
        ListSpec(Student, fields=["name"], default_sort=["-guardian_phone"])


def test_list_spec_refuses_partial_match_and_grouping_on_a_sealed_column() -> None:
    with pytest.raises(ImproperlyConfigured):
        ListSpec(Student, fields=["name"], filters={"guardian_phone": ["icontains"]})
    with pytest.raises(ImproperlyConfigured):
        ListSpec(Student, fields=["name"], group_by=["guardian_phone"])


def test_list_spec_allows_exact_on_a_sealed_column_with_an_index() -> None:
    spec = ListSpec(
        Student, fields=["name", "guardian_phone"], filters={"guardian_phone": ["exact"]}
    )
    assert "guardian_phone" in spec.fields


def _rrn_codes(basis: str | None, sealed: bool) -> set[str]:
    class Holder(models.Model):  # noqa: DJ008 — 점검만 읽는 임시 모델
        secret_no = EncryptedField() if sealed else models.CharField(max_length=20)
        kit_fields: ClassVar[FieldRules] = {
            "secret_no": FieldRule(pii="rrn", legal_basis=basis),
        }

        class Meta:
            app_label = "booking"

    found = privacy_checks._rrn("booking.Holder", Holder, "secret_no", basis)
    apps.all_models["booking"].pop("holder", None)
    return {str(message.id) for message in found}


def test_rrn_needs_a_legal_basis_and_a_sealed_column() -> None:
    assert _rrn_codes("소득세법 제145조", sealed=True) == set()
    assert _rrn_codes(None, sealed=True) == {"kit_privacy.E004"}
    assert _rrn_codes("  ", sealed=True) == {"kit_privacy.E004"}
    assert _rrn_codes("소득세법 제145조", sealed=False) == {"kit_privacy.E005"}
    assert _rrn_codes(None, sealed=False) == {"kit_privacy.E004", "kit_privacy.E005"}


def test_encrypted_field_check_is_clean_for_the_demo() -> None:
    assert core_checks.check_encrypted_fields() == []


def test_blind_index_must_follow_a_sealed_source() -> None:
    class Orphan(models.Model):  # noqa: DJ008 — 점검만 읽는 임시 모델
        plain = models.CharField(max_length=20)
        plain_idx = BlindIndexField("plain")

        class Meta:
            app_label = "booking"

    try:
        codes = {
            str(m.id) for m in core_checks.check_encrypted_fields([apps.get_app_config("booking")])
        }
    finally:
        apps.all_models["booking"].pop("orphan", None)
    assert "kit_core.E171" in codes


def test_missing_library_and_missing_keys_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crypto, "available", lambda: False)
    codes = {str(m.id) for m in core_checks.check_encrypted_fields()}
    assert codes == {"kit_core.E172"}


def test_missing_keys_outside_dev_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(crypto.ENV_KEYS, raising=False)
    monkeypatch.setattr(
        boundary, "current_policy", lambda: type("P", (), {"fake_allowed": False})()
    )
    codes = {str(m.id) for m in core_checks.check_encrypted_fields()}
    assert codes == {"kit_core.E173"}


def test_sealing_without_the_library_is_501(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real: Any = builtins.__import__

    def refuse(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("cryptography"):
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", refuse)
    with pytest.raises(FeatureUnavailable) as failed:
        crypto.seal("값", "booking.student.guardian_phone")
    assert failed.value.status == 501


def _raw_secret(pk: str) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT secret FROM kit_notify_webhookendpoint WHERE id = %s", [pk])
        return str(cursor.fetchone()[0])


def test_webhook_secret_is_sealed_and_never_printed(tenant: Tenant) -> None:
    hook = WebhookEndpoint.objects.create(tenant=tenant, secret="whsec-plain-value")
    assert _raw_secret(hook.pk).startswith("enc1:")
    assert "whsec-plain-value" not in _raw_secret(hook.pk)
    assert WebhookEndpoint.objects.get(pk=hook.pk).secret == "whsec-plain-value"
    assert "whsec-plain-value" not in repr(hook) and "whsec-plain-value" not in str(hook)


def test_legacy_plaintext_webhook_secret_is_sealed_by_rotate(tenant: Tenant) -> None:
    hook = WebhookEndpoint.objects.create(tenant=tenant, secret="whsec-plain-value")
    with connection.cursor() as cursor:  # 봉인 도입 전의 행
        cursor.execute(
            "UPDATE kit_notify_webhookendpoint SET secret = %s WHERE id = %s",
            ["whsec-legacy", hook.pk],
        )
    assert WebhookEndpoint.objects.get(pk=hook.pk).secret == "whsec-legacy"
    run = keys.rotate()
    assert run.status == "done"
    assert _raw_secret(hook.pk).startswith("enc1:")
    assert WebhookEndpoint.objects.get(pk=hook.pk).secret == "whsec-legacy"


def test_ledger_slot_is_checked_only_when_a_policy_is_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    off = {"ALLOW_FAKE": False, "DEMO_MODE": False}
    from django.conf import settings

    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, **off}):
        monkeypatch.setattr(
            boundary,
            "current_policy",
            lambda: type("P", (), {"fake_allowed": False, "demo": False, "demo_live": False})(),
        )
        monkeypatch.setattr(retention, "_policies", {})
        assert not [p for p in boundary.problems() if p.slot == "privacy.ledger"]
        monkeypatch.setattr(retention, "_policies", {"x": object()})
        assert [p for p in boundary.problems() if p.slot == "privacy.ledger"]


def test_log_redaction_masks_name_keys_too() -> None:
    """`name` 종류도 로그·감사 메타의 키 마스킹에서 빼지 않는다."""
    from sandcorp_kit.core import logs

    shown = logs.redact(
        {"name": "김가람", "phone": "010-1111-2222", "nested": [{"name": "홍길동"}]}
    )
    assert shown == {"name": "김*람", "phone": "010-****-2222", "nested": [{"name": "홍*동"}]}


def test_log_filter_keeps_record_attributes_and_masks_args_and_extra() -> None:
    """`LogRecord.name`(로거 이름)은 그대로, 인자의 `name` 키·`extra` 의 개인정보 키는 가려진다."""
    import logging

    from sandcorp_kit.core.logs import RedactSecrets

    record = logging.LogRecord(
        "sandcorp_kit.ops", logging.INFO, "p", 1, "%s", ({"name": "김가람"},), None
    )
    record.__dict__["phone"] = "010-1111-2222"  # `extra={"phone": …}` 가 하는 일
    assert RedactSecrets().filter(record)
    assert record.name == "sandcorp_kit.ops" and record.levelname == "INFO"
    assert record.args == {"name": "김*람"}  # 인자 하나가 사전이면 `args` 가 그 사전이다
    assert record.__dict__["phone"] == "010-****-2222"
