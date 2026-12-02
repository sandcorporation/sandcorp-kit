"""시험용 SMTP — Django SMTP 백엔드는 그대로 두고 `smtplib.SMTP` 자리만 대본대로 실패하는 가짜로.

    with scripted_smtp(monkeypatch, at="data", error="disconnected") as server:
        ...
    assert server.mails == []

`at`: connect(연결)·mail(MAIL/RCPT — DATA 앞)·data(DATA 명령 뒤)·quit(DATA 250 으로 접수된 뒤 QUIT).
`error`: refused·disconnected·timeout·`reply <코드>`·`recipients <코드>`.
"""

from __future__ import annotations

import smtplib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

import django
import pytest
from django.conf import settings
from django.core.mail.utils import DNS_NAME
from django.test import override_settings

from sandcorp_kit.core.mail import GUARDED_BACKEND

SMTP_BACKEND = "django.core.mail.backends.smtp.EmailBackend"


@dataclass
class Server:
    at: str | None = None
    error: str = ""
    mails: list[bytes] = field(default_factory=list)
    timeouts: list[float | None] = field(default_factory=list)

    def fail(self, where: str) -> None:
        if where != self.at:
            return
        kind, _, code = self.error.partition(" ")
        if kind == "refused":
            raise ConnectionRefusedError("연결 거부")
        if kind == "timeout":
            raise TimeoutError("시간 초과")
        if kind == "disconnected":
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        if kind == "recipients":
            raise smtplib.SMTPRecipientsRefused({"a@academy.test": (int(code), b"no")})
        if kind == "reply" and where == "data":
            raise smtplib.SMTPDataError(int(code), b"data refused")
        if kind == "reply":
            raise smtplib.SMTPResponseException(int(code), b"refused")
        raise AssertionError(f"모르는 오류 {self.error}")


def _fake(server: Server) -> type:
    class FakeSmtp:
        def __init__(self, host: str = "", port: int = 0, **kwargs: object) -> None:
            timeout = kwargs.get("timeout")
            server.timeouts.append(timeout if isinstance(timeout, float | int) else None)
            server.fail("connect")

        def starttls(self, **kwargs: object) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            return None

        def sendmail(self, sender: str, to: Sequence[str], msg: bytes) -> dict[str, object]:
            server.fail("mail")
            self.data(msg)
            return {}

        def data(self, msg: bytes) -> tuple[int, bytes]:
            server.fail("data")
            server.mails.append(msg)
            return 250, b"ok"

        def quit(self) -> None:
            server.fail("quit")

        def close(self) -> None:
            return None

    return FakeSmtp


@contextmanager
def scripted_smtp(
    monkeypatch: pytest.MonkeyPatch, *, at: str | None = None, error: str = "", **options: object
) -> Iterator[Server]:
    """`options` 는 메일 설정(`timeout` 등). 배포처럼 기본 연결은 `GuardedBackend`, 안은 SMTP."""
    server = Server(at, error)
    monkeypatch.setattr(smtplib, "SMTP", _fake(server))
    monkeypatch.setattr(DNS_NAME, "_fqdn", "kit.test", raising=False)
    if django.VERSION >= (6, 1):
        options.setdefault("host", "localhost")  # 6.1 SMTP 는 host 를 요구한다(가짜라 연결 안 함)
        change = override_settings(
            MAILERS={"default": {"BACKEND": GUARDED_BACKEND, "OPTIONS": dict(options)}}
        )
    else:
        names = {f"EMAIL_{name.upper()}": value for name, value in options.items()}
        change = override_settings(EMAIL_BACKEND=GUARDED_BACKEND, **names)
    inner = override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "EMAIL_BACKEND": SMTP_BACKEND})
    with change, inner:
        yield server
