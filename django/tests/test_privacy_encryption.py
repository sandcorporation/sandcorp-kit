"""필드 암호화(M13) — 봉인·키 묶음·블라인드 인덱스·키 회전과 운영 제거·폐기·복구 키."""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from booking.models import Student
from django.conf import settings
from django.core.exceptions import FieldError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import override_settings

from sandcorp_kit.core import crypto
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import blind_q
from sandcorp_kit.core.errors import Conflict, KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.privacy import keys

AAD = "booking.student.guardian_phone"
K1, K2, INDEX = crypto.new_key(), crypto.new_key(), crypto.new_key()
PHONE = "010-1111-2222"


@contextmanager
def ring(operating: str, recovery: str = "", index: str = f"i1:{INDEX}") -> Iterator[None]:
    conf = {"KEYS": operating, "RECOVERY_KEYS": recovery, "INDEX_KEY": index}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "CRYPTO": conf}):
        yield


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    made = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(made):
        yield made


def _raw(pk: int) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT guardian_phone FROM booking_student WHERE id = %s", [pk])
        return str(cursor.fetchone()[0])


def _run(*args: str) -> str:
    out = io.StringIO()
    call_command("kit_privacy", *args, stdout=out)
    return out.getvalue()


def test_seal_roundtrip_and_shape() -> None:
    token = crypto.seal("비밀", AAD)
    assert token.startswith("enc1:dev:") and "비밀" not in token
    assert crypto.unseal(token, AAD) == "비밀"
    assert crypto.seal("비밀", AAD) != token  # 봉인마다 새 nonce


def test_ciphertext_is_bound_to_its_column() -> None:
    token = crypto.seal("비밀", AAD)
    with pytest.raises(crypto.DecryptionFailed) as failed:
        crypto.unseal(token, "booking.student.email")
    assert "비밀" not in str(failed.value)


def test_tampered_value_does_not_open() -> None:
    token = crypto.seal("비밀", AAD)
    head, _, body = token.rpartition(":")
    flipped = head + ":" + ("A" if body[0] != "A" else "B") + body[1:]
    with pytest.raises(crypto.DecryptionFailed):
        crypto.unseal(flipped, AAD)


def test_fixed_nonce_vector() -> None:
    with ring(f"k1:{K1}"):
        nonce = bytes(range(12))
        first = crypto.seal("x", AAD, nonce=nonce)
        assert first == crypto.seal("x", AAD, nonce=nonce)
        assert first.startswith("enc1:k1:")
        assert crypto.unseal(first, AAD) == "x"


def test_no_key_is_a_config_error_outside_dev() -> None:
    from sandcorp_kit.core.ext import boundary

    with (
        ring(""),
        override_settings(
            SANDCORP_KIT={**settings.SANDCORP_KIT, "CRYPTO": {}, "ALLOW_FAKE": False}
        ),
        pytest.MonkeyPatch.context() as patch,
    ):
        patch.setattr(boundary, "current_policy", lambda: type("P", (), {"fake_allowed": False})())
        patch.delenv(crypto.ENV_KEYS, raising=False)
        with pytest.raises(KitConfigError) as error:
            crypto.keys()
    assert crypto.ENV_KEYS in str(error.value)


def test_keys_repr_hides_material() -> None:
    with ring(f"k1:{K1}"):
        text = repr(crypto.keys())
    assert K1 not in text and "k1" in text


def test_operating_and_recovery_must_not_share_an_id() -> None:
    with ring(f"k1:{K1}", recovery=f"k1:{K2}"), pytest.raises(KitConfigError):
        crypto.keys()


def test_field_is_sealed_at_rest_and_found_by_blind_index(tenant: Tenant) -> None:
    student = Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
    assert _raw(student.pk).startswith("enc1:") and PHONE not in _raw(student.pk)
    assert Student.objects.get(pk=student.pk).guardian_phone == PHONE
    # 정규화(숫자만) — 하이픈 유무와 상관없이 같은 인덱스
    found = Student.objects.filter(blind_q(Student, "guardian_phone", "01011112222"))
    assert [s.pk for s in found] == [student.pk]
    assert not Student.objects.filter(blind_q(Student, "guardian_phone", "010-9999-9999")).exists()
    assert not Student.objects.filter(blind_q(Student, "guardian_phone", "")).exists()


def test_sealed_column_refuses_other_lookups(tenant: Tenant) -> None:
    for name in ("guardian_phone", "guardian_phone__icontains", "guardian_phone__gte"):
        with pytest.raises(FieldError):
            list(Student.objects.filter(**{name: PHONE}))
    assert not Student.objects.filter(guardian_phone__isnull=True).exists()


def test_empty_value_is_stored_as_is(tenant: Tenant) -> None:
    student = Student.objects.create(name="가람", phone="010-0000-0001")
    assert _raw(student.pk) == ""
    assert student.guardian_phone_idx == ""


def test_legacy_plaintext_reads_and_is_sealed_by_rotate(tenant: Tenant) -> None:
    student = Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
    with connection.cursor() as cursor:  # 봉인 도입 전의 값을 흉내 낸다
        cursor.execute(
            "UPDATE booking_student SET guardian_phone = %s, guardian_phone_idx = '' WHERE id = %s",
            [PHONE, student.pk],
        )
    assert Student.objects.get(pk=student.pk).guardian_phone == PHONE
    assert keys.status().plaintext == 1
    run = keys.rotate()
    assert (run.status, run.done, run.total) == ("done", 1, 1)
    assert _raw(student.pk).startswith("enc1:")
    assert Student.objects.filter(blind_q(Student, "guardian_phone", PHONE)).exists()


def test_rotate_retire_destroy_flow(tenant: Tenant) -> None:
    with ring(f"k1:{K1}"):
        student = Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
        backup_sealed = _raw(student.pk)
    assert backup_sealed.startswith("enc1:k1:")

    with ring(f"k2:{K2},k1:{K1}"):  # 새 키를 맨 앞에 — 옛 값은 그대로 읽힌다
        assert Student.objects.get(pk=student.pk).guardian_phone == PHONE
        fresh = Student.objects.create(name="나래", phone="010-0000-0002", guardian_phone=PHONE)
        assert _raw(fresh.pk).startswith("enc1:k2:")
        assert keys.status().by_kid == {"k1": 1, "k2": 1}
        with pytest.raises(Conflict):  # 옛 키 값이 남아 있으면 거부
            keys.retire("k1")
        with pytest.raises(Conflict):  # 지금 쓰기 키는 못 뺀다
            keys.retire("k2")
        run = keys.rotate()
        assert (run.status, run.done, run.total) == ("done", 1, 1)
        assert keys.status().by_kid == {"k2": 2}
        assert keys.rotate().total == 0  # 다시 돌려도 할 일 없음
        keys.retire("k1")
        assert keys.readiness() == "retired_key_in_use:k1"  # 아직 운영 묶음에 남아 있다

    with ring(f"k2:{K2}", recovery=f"k1:{K1}"):
        assert keys.readiness() == "ok"
        assert Student.objects.get(pk=student.pk).guardian_phone == PHONE
        # 백업 복원: 옛 키 값이 돌아온다. 복구 키로 읽히고 rotate 가 현재 키로 바꾼다.
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE booking_student SET guardian_phone = %s WHERE id = %s",
                [backup_sealed, student.pk],
            )
        assert Student.objects.get(pk=student.pk).guardian_phone == PHONE
        assert keys.rotate().status == "done"
        assert _raw(student.pk).startswith("enc1:k2:")
        with pytest.raises(Conflict):  # 백업 보관 기간(6개월) 전이다
            keys.destroy("k1")
        with use_clock(FixedClock(datetime(2099, 1, 1, tzinfo=UTC))):
            assert keys.destroy("k1").destroyed_at is not None
        assert keys.readiness() == "destroyed_key_present:k1"  # 폐기한 키를 복구 묶음에서 내린다
    with ring(f"k2:{K2}"):
        assert keys.readiness() == "ok"


def test_destroy_needs_retire_first(tenant: Tenant) -> None:
    with ring(f"k2:{K2},k1:{K1}"), pytest.raises(Conflict):
        keys.destroy("k1")


def test_rotate_reports_values_it_cannot_open(tenant: Tenant) -> None:
    with ring(f"k1:{K1}"):
        student = Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
    with ring(f"k2:{K2}"):  # k1 을 묶음에서 잃어버렸다 — 복구 키를 적재하지 않은 복원
        run = keys.rotate()
        assert (run.status, run.done) == ("failed", 0)
        with pytest.raises(crypto.DecryptionFailed) as error:
            Student.objects.get(pk=student.pk)
    assert "k1" in str(error.value) and K1 not in str(error.value)


def test_reindex_recomputes_with_a_new_index_key(tenant: Tenant) -> None:
    other = crypto.new_key()
    with ring(f"k1:{K1}"):
        student = Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
        old = Student.objects.get(pk=student.pk).guardian_phone_idx
    with ring(f"k1:{K1}", index=f"i2:{other}"):
        assert not Student.objects.filter(blind_q(Student, "guardian_phone", PHONE)).exists()
        assert keys.reindex() == 1
        found = Student.objects.filter(blind_q(Student, "guardian_phone", PHONE)).get()
        assert found.pk == student.pk and found.guardian_phone_idx != old
        assert keys.reindex() == 0


def test_serialized_value_carries_the_sealed_text(tenant: Tenant) -> None:
    from django.core import serializers

    Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
    dumped = serializers.serialize("json", Student.objects.all())
    assert PHONE not in dumped and "enc1:" in dumped


def test_commands_report_status_and_refuse(tenant: Tenant) -> None:
    Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
    shown = _run("keys")
    assert "쓰기 키 dev" in shown and "dev: 1건" in shown and PHONE not in shown
    assert _run("rotate").startswith("rotate done 0/0")
    assert _run("reindex").strip() == "reindex 0"
    with pytest.raises(CommandError):
        _run("retire", "dev")  # 지금 쓰기 키
    with pytest.raises(CommandError):
        _run("destroy", "old")  # 운영에서 빼지 않은 키
    with pytest.raises(CommandError):
        _run("reapply-purges", "--ledger", "/nonexistent-ledger-folder")


def test_rotate_command_fails_when_values_stay_sealed(tenant: Tenant) -> None:
    with ring(f"k1:{K1}"):
        Student.objects.create(name="가람", phone="010-0000-0001", guardian_phone=PHONE)
    with ring(f"k2:{K2}"), pytest.raises(CommandError):
        _run("rotate")
