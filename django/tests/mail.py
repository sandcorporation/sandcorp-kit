"""시험용 메일 백엔드 — 정한 오류를 차례로 던지고, 다 쓰면 locmem 으로 보낸다."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import django
from django.core.mail.backends.locmem import EmailBackend
from django.core.mail.message import EmailMessage
from django.test import override_settings

_errors: list[Exception] = []


class FailingBackend(EmailBackend):
    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        if _errors:
            raise _errors.pop(0)
        return super().send_messages(email_messages)


@contextmanager
def failing_mail(errors: Sequence[Exception]) -> Iterator[None]:
    """Django 6.1 부터는 `MAILERS`, 그 전에는 `EMAIL_BACKEND`(6.1 에서 사용 중단 경고)."""
    _errors[:] = list(errors)
    path = "tests.mail.FailingBackend"
    if django.VERSION >= (6, 1):
        change = override_settings(MAILERS={"default": {"BACKEND": path}})
    else:
        change = override_settings(EMAIL_BACKEND=path)
    try:
        with change:
            yield
    finally:
        _errors.clear()
