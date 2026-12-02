"""SMTP 메일 채널 어댑터 — Django 메일 설정(5.2–6.0 `EMAIL_BACKEND`, 6.1 `MAILERS`)으로 보낸다."""

from __future__ import annotations

import hashlib
import logging
import smtplib
from collections.abc import Buffer
from typing import TYPE_CHECKING, ClassVar, Protocol

from django.conf import settings
from django.core import mail
from django.core.mail import EmailMessage
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.backends.smtp import EmailBackend as SmtpBackend

from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import NeedsHuman, Rejected, Transient
from sandcorp_kit.core.ext import Adapter
from sandcorp_kit.notify.channels import SendResult

if TYPE_CHECKING:
    from sandcorp_kit.notify.channels import Delivery
    from sandcorp_kit.notify.models import Message

log = logging.getLogger(__name__)


def message_id(idempotency_key: str) -> str:
    """메일 `Message-ID`. 같은 멱등 키면 같은 값 — 받는 쪽이 중복을 알아볼 수 있다."""
    digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:32]
    domain = str(settings.DEFAULT_FROM_EMAIL).rpartition("@")[2] or "localhost"
    return f"<{digest}@{domain}>"


class DataLost(smtplib.SMTPServerDisconnected):
    """`DATA` 명령을 보낸 뒤 서버 응답 없이 끊김·시간 초과 — 받았는지 모른다(`effect=possible`)."""


def mailer() -> BaseEmailBackend:
    """기본 메일러(6.1 `mail.mailers.default`, 그 전 `get_connection()`)."""
    mailers = getattr(mail, "mailers", None)
    if mailers is not None:
        backend: BaseEmailBackend = mailers.default
        return backend
    return mail.get_connection(fail_silently=False)


def smtp_backend(backend: object) -> SmtpBackend | None:
    """메일러가 SMTP 면 그 백엔드(`GuardedBackend` 면 안의 것), 아니면 None."""
    inner = getattr(backend, "inner", backend)
    return inner if isinstance(inner, SmtpBackend) else None


class _SendsData(Protocol):
    def data(self, msg: Buffer | str) -> tuple[int, bytes]: ...


def _watch_data(connection: _SendsData) -> None:
    """이 연결의 `data()` 가 응답 없이 끊기면 `DataLost` 로 바꾼다(서버가 답한 거절은 그대로)."""
    send_data = connection.data

    def data(msg: Buffer | str) -> tuple[int, bytes]:
        try:
            return send_data(msg)
        except smtplib.SMTPResponseException:
            raise
        except OSError as error:  # 끊김(SMTPServerDisconnected)·시간 초과·소켓 오류
            raise DataLost(f"DATA 뒤 {type(error).__name__}: {error}") from error

    connection.data = data  # type: ignore[method-assign]  # 이 연결 하나만 감싼다


class SmtpChannel(Adapter):
    """Django 메일 설정(5.2–6.0 `EMAIL_BACKEND`, 6.1 `MAILERS`)으로 보낸다.

    SMTP 는 보낸 메일을 다시 조회할 수 없다(능력 없음). 같은 멱등 키는 같은
    `Message-ID` 로 나간다. SMTP 백엔드면 `DATA` 뒤 끊김(응답 없음)을 `NeedsHuman` → Outbox
    `unknown` 으로 가른다(core.md 「관문 밖」 SMTP ①) — 그 앞 끊김은 `Transient`(재시도).
    """

    name: ClassVar[str] = "smtp"
    fake: ClassVar[bool] = False

    def send(self, message: Message) -> SendResult:
        guard_effect("채널 send")
        mid = message_id(message.idempotency_key)
        email = EmailMessage(
            subject=message.subject,
            body=message.body,
            to=[message.recipient],
            headers={"Message-ID": mid},
        )
        try:
            _deliver(mailer(), email)
        except DataLost as error:
            raise NeedsHuman(str(error)) from error
        except smtplib.SMTPResponseException as error:
            raise _by_code(error.smtp_code, str(error)) from error
        except smtplib.SMTPRecipientsRefused as error:
            codes = [code for code, _ in error.recipients.values()]
            temporary = bool(codes) and all(400 <= c < 500 for c in codes)
            raise (Transient if temporary else Rejected)(str(error)) from error
        except (smtplib.SMTPException, OSError) as error:
            # 연결 끊김·시간 초과 등 — DATA 앞이라 서버가 메일을 받지 않았다.
            raise Transient(f"{type(error).__name__}: {error}") from error
        return SendResult(mid)

    def lookup(self, idempotency_key: str) -> SendResult | None:
        raise NotImplementedError("SMTP 는 재조회할 수 없다")

    def status(self, provider_id: str) -> Delivery:
        raise NotImplementedError("SMTP 는 전달 결과를 알 수 없다")


def _deliver(backend: BaseEmailBackend, email: EmailMessage) -> None:
    """보내기는 늘 메일러로(`GuardedBackend` 의 효과 입구를 거친다). SMTP 면 먼저 열어 연결의
    `data()` 를 지켜본다."""
    smtp = smtp_backend(backend)
    if smtp is None:
        backend.send_messages([email])
        return
    opened = backend.open()
    try:
        if smtp.connection is not None:
            _watch_data(smtp.connection)
        backend.send_messages([email])
    except BaseException:
        if opened:
            _close_quietly(backend)
        raise
    if opened:
        _close_quietly(backend)


def _close_quietly(backend: BaseEmailBackend) -> None:
    """연결 닫기(QUIT)의 실패는 삼킨다. DATA 가 250 으로 접수된 뒤의 QUIT 시간 초과·소켓 오류가
    `Transient`(재시도)가 되면 이미 받은 메일이 다시 나간다 — 닫기는 보낸 결과에 쓰지 않는다."""
    try:
        backend.close()
    except (smtplib.SMTPException, OSError) as error:
        log.warning("메일 연결 닫기 실패 — 보낸 결과와 무관: %s: %s", type(error).__name__, error)


def _by_code(code: int, text: str) -> Exception:
    return Transient(text) if 400 <= code < 500 else Rejected(text)
