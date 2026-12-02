"""`kit_check --demo`(K33 ①) — 공개 데모에는 가짜 데이터만 있다.

fake 아닌 어댑터·실제 키·실제 수신 번호·`example.com` 밖의 메일이 하나라도 있으면 실패한다.
출력에는 값이 아니라 어디(모델·칸)와 건수만 나온다.
"""

import io
from typing import Any, ClassVar

import pytest
from booking.models import Student
from django.core.management import CommandError, call_command

from sandcorp_kit.core import deploy
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant

pytestmark = pytest.mark.django_db

PASSWORD = "demo-pass-1234"


@pytest.fixture
def demo(settings: Any) -> dict[str, Any]:
    """공개 데모 설정 — 알림 채널 전부 fake, 소셜 제공자 없음."""
    kit = dict(settings.SANDCORP_KIT)
    kit["DEMO_MODE"] = True
    kit["SLOTS"] = {"notify.channel": dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")}
    kit["AUTH"] = {**kit["AUTH"], "PROVIDERS": {}}
    settings.SANDCORP_KIT = kit
    return kit


def _check() -> str:
    err = io.StringIO()
    try:
        call_command("kit_check", "--demo", stderr=err, stdout=io.StringIO())
    except CommandError:
        return "FAIL\n" + err.getvalue()
    return "OK\n" + err.getvalue()


def _student(phone: str, email: str = "", **extra: Any) -> None:
    hanbit, _ = Tenant.objects.get_or_create(slug="hanbit", defaults={"name": "한빛"})
    with with_tenant(hanbit):
        Student.objects.create(name="가상 학생", phone=phone, email=email, **extra)


def test_seeded_demo_passes(demo: dict[str, Any]) -> None:
    call_command("demo_seed", password=PASSWORD)
    assert _check().startswith("OK"), _check()


@pytest.mark.parametrize(
    "phone",
    [
        "010-1234-5678",  # 실제 휴대전화
        "010-0001-0001",  # 데모 범위 밖
        "0502-1234-5678",  # 안심번호(050x)
        "1588-1234",  # 대표번호
        "+82 10 1234 5678",  # 국제 표기
    ],
)
def test_real_phone_numbers_fail_without_printing_them(demo: dict[str, Any], phone: str) -> None:
    _student(phone)
    out = _check()
    assert out.startswith("FAIL")
    assert "booking.Student.phone" in out
    digits = "".join(ch for ch in phone if ch.isdigit())
    assert digits not in out.replace("-", "").replace(" ", "")


def test_encrypted_guardian_phone_is_checked_too(demo: dict[str, Any]) -> None:
    _student("010-0000-0001", guardian_phone="010-5555-4444")
    out = _check()
    assert "booking.Student.guardian_phone" in out
    assert "5555" not in out


def test_demo_numbers_and_example_mails_pass(demo: dict[str, Any]) -> None:
    _student("010-0000-0001", "student0001@example.com", guardian_phone="010-0000-9999")
    assert _check().startswith("OK"), _check()


def test_mail_outside_example_com_fails(demo: dict[str, Any]) -> None:
    _student("010-0000-0001", "someone@gmail.com")
    out = _check()
    assert "booking.Student.email" in out
    assert "gmail" not in out


def test_demo_mode_must_be_on(demo: dict[str, Any], settings: Any) -> None:
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "DEMO_MODE": False}
    assert "데모 demo_mode" in _check()


def test_non_fake_adapter_binding_fails(demo: dict[str, Any], settings: Any) -> None:
    kit = {**settings.SANDCORP_KIT, "ADAPTERS": {"payments.gateway": {"toss": {"live": {}}}}}
    settings.SANDCORP_KIT = kit
    assert "demo_adapter: payments.gateway/toss: fake 가 아니다" in _check()


def test_non_fake_slot_choice_fails(demo: dict[str, Any], settings: Any) -> None:
    kit = {**settings.SANDCORP_KIT, "SLOTS": {"notify.channel": {"email": "smtp"}}}
    settings.SANDCORP_KIT = kit
    assert "notify.channel: 바인딩 'smtp' 은 fake 가 아니다" in _check()


def test_real_secret_option_fails_without_printing_it(demo: dict[str, Any], settings: Any) -> None:
    accounts = {"default": {"ID": "x", "OPTIONS": {"API_KEY": "sk-live-very-secret"}}}
    kit = {**settings.SANDCORP_KIT, "ADAPTERS": {"notify.channel": {"fake": accounts}}}
    settings.SANDCORP_KIT = kit
    out = _check()
    assert "demo_key" in out
    assert "sk-live" not in out


def test_social_providers_fail(demo: dict[str, Any], settings: Any) -> None:
    auth = {**settings.SANDCORP_KIT["AUTH"], "PROVIDERS": {"kakao": {"client_id": "a"}}}
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "AUTH": auth}
    assert "demo_provider" in _check()


def test_real_mail_account_fails(demo: dict[str, Any], settings: Any) -> None:
    if hasattr(settings, "MAILERS"):  # Django 6.1 — 메일 계정은 MAILERS 옵션에 있다
        mailers = {
            "default": {**settings.MAILERS["default"], "OPTIONS": {"password": "mail-secret"}}
        }
        settings.MAILERS = mailers
        name = "MAILERS"
    else:
        settings.EMAIL_HOST_PASSWORD = "mail-secret"
        name = "EMAIL_HOST_PASSWORD"
    out = _check()
    assert name in out
    assert "mail-secret" not in out


def test_non_fake_ai_route_fails(demo: dict[str, Any], settings: Any) -> None:
    ai = {"ROUTES": {"summary.daily": ["fake:demo-small", "vendor:big"]}}
    settings.SANDCORP_KIT = {**settings.SANDCORP_KIT, "AI": ai}
    assert "AI 경로 summary.daily: fake 모델이 아니다" in _check()


def test_real_encryption_key_fails(demo: dict[str, Any]) -> None:
    from sandcorp_kit.core import crypto

    class Ring:
        operating: ClassVar[dict[str, bytes]] = {"prod-2026": b"x" * 32}

    original = crypto.keys
    crypto.keys = lambda: Ring()  # type: ignore[assignment, return-value]
    try:
        names = [f.name for f in deploy.demo_findings()]
    finally:
        crypto.keys = original
    assert "demo_key" in names


def test_without_the_flag_nothing_demo_is_checked(settings: Any) -> None:
    _student("010-1234-5678")
    err = io.StringIO()
    call_command("kit_check", stderr=err, stdout=io.StringIO())
    assert "데모" not in err.getvalue()
