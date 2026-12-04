"""`spec/vectors/core/compat/outbound/password-reset.json` 실행기 — 재설정 메일 SMTP ②."""

from collections.abc import Sequence

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.core.mail.backends.locmem import EmailBackend
from django.core.mail.message import EmailMessage
from django.test import Client

from sandcorp_kit.auth.models import PasswordResetToken
from tests.vectors import Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("core/compat/outbound/password-reset.json")
KEYS = {"email", "smtp"}
FAILURES: dict[str, type[OSError]] = {"refused": ConnectionRefusedError, "timeout": TimeoutError}


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_password_reset_smtp_compat(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    User.objects.create_user("kim", "kim@example.test", "correct-horse-battery")
    failure = FAILURES.get(case.get("smtp", ""))
    if failure is not None:

        def down(self: EmailBackend, messages: Sequence[EmailMessage]) -> int:
            raise failure("SMTP 연결 실패")

        monkeypatch.setattr(EmailBackend, "send_messages", down)
    client = Client(raise_request_exception=False)
    response = client.post(
        "/kit/auth/password/reset/", {"email": case["email"]}, content_type="application/json"
    )
    expect = case["expect"]
    assert response.status_code == expect["status"]
    if "body" in expect:
        assert response.json() == expect["body"]
    assert len(mail.outbox) == expect["mails"]
    assert PasswordResetToken.objects.count() == expect["tokens"]
