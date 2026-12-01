"""알림 메일 — `notify.send`·Outbox·fake·smtp(spec/modules/notify.md)."""

from __future__ import annotations

import smtplib
import ssl
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.core import mail
from django.db import transaction

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound, Rejected, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.notify import service, signals, slots
from sandcorp_kit.notify.checks import check_smtp_timeout, check_smtp_tls
from sandcorp_kit.notify.fake import FakeChannel, SimulatedCrash
from sandcorp_kit.notify.models import Message, Template
from sandcorp_kit.notify.smtp import mailer, message_id, smtp_backend
from tests import event_compat
from tests.channels import smtp_channel
from tests.mail import failing_mail
from tests.smtp import scripted_smtp

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        Template(
            key="hello", channel="email", subject="#{name} 님", body="안녕하세요 #{name} 님"
        ).save()
        yield tenant


@pytest.fixture
def fake() -> Iterator[FakeChannel]:
    channel = FakeChannel()
    with slots.channel.override({"email": channel}):
        yield channel


def _send(**kwargs: object) -> Message:
    return service.send("hello", to="a@academy.test", vars={"name": "가상"}, **kwargs)  # type: ignore[arg-type]


def test_render_and_send(tenant: Tenant, fake: FakeChannel, clock: FixedClock) -> None:
    sent: list[str] = []
    signals.message_sent.connect(
        lambda message, **_: sent.append(message.provider_id), weak=False, dispatch_uid="t"
    )
    try:
        message = _send()
        assert (message.status, message.subject, message.body) == (
            "queued",
            "가상 님",
            "안녕하세요 가상 님",
        )
        assert worker.run_once("w").done == 1
    finally:
        signals.message_sent.disconnect(dispatch_uid="t")
    message.refresh_from_db()
    assert (message.status, message.provider_id, message.accepted_at) == (
        "accepted",
        "fake-1",
        START,
    )
    assert message.delivered_at is None  # 접수와 전달은 따로
    assert [s.recipient for s in fake.sent] == ["a@academy.test"]
    assert sent == ["fake-1"]


def test_missing_variable_fails_before_send(tenant: Tenant, fake: FakeChannel) -> None:
    with pytest.raises(InvalidArgs) as error:
        service.send("hello", to="a@academy.test", vars={})
    assert error.value.fields == {"vars.name": ["required"]}
    assert not Message.objects.exists() and not Outbox.objects.exists()


def test_unknown_template(tenant: Tenant) -> None:
    with pytest.raises(NotFound):
        service.send("nope", to="a@academy.test")


def test_same_template_recipient_target_is_sent_once(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    assert _send().pk == _send().pk
    assert _send(idempotency_key="other").pk != _send().pk
    worker.run_once("w")
    assert len(fake.sent) == 2


def test_rollback_leaves_no_message(tenant: Tenant, fake: FakeChannel) -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        _send()
        raise RuntimeError
    assert not Message.objects.exists() and not Outbox.objects.exists()


def test_due_at_holds_message(tenant: Tenant, fake: FakeChannel, clock: FixedClock) -> None:
    _send(due_at=datetime(2026, 3, 3, 9, 0, tzinfo=UTC))
    worker.run_once("w")
    assert fake.sent == []
    clock.advance(86400)
    worker.run_once("w")
    assert len(fake.sent) == 1


def test_temporary_error_retries_then_accepts(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    fake.fail = [Transient("421 바쁨")]
    message = _send()
    assert worker.run_once("w").retried == 1
    message.refresh_from_db()
    assert (message.status, message.error, message.attempts) == ("queued", "421 바쁨", 1)
    clock.advance(60)
    assert worker.run_once("w").done == 1
    message.refresh_from_db()
    assert (message.status, message.attempts, len(fake.sent)) == ("accepted", 2, 1)


def test_permanent_error_fails_at_once(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    failed: list[str] = []
    signals.message_failed.connect(
        lambda error, **_: failed.append(error), weak=False, dispatch_uid="t"
    )
    fake.fail = [Rejected("550 없는 주소")]
    try:
        message = _send()
        assert worker.run_once("w").dead == 1
    finally:
        signals.message_failed.disconnect(dispatch_uid="t")
    message.refresh_from_db()
    assert (message.status, message.error) == ("failed", "550 없는 주소")
    assert failed == ["550 없는 주소"]


def test_crash_after_send_is_looked_up_not_resent(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    fake.crash_after_send = 1
    message = _send()
    with pytest.raises(SimulatedCrash):
        worker.run_once("w1")
    clock.advance(301)
    assert worker.run_once("w2").done == 1
    message.refresh_from_db()
    assert (message.status, len(fake.sent)) == ("accepted", 1)


def test_cancelled_message_is_not_sent(
    tenant: Tenant, fake: FakeChannel, clock: FixedClock
) -> None:
    message = _send()
    Message.objects.filter(pk=message.pk).update(status="cancelled")
    assert worker.run_once("w").done == 1
    assert fake.sent == []


def test_smtp_sends_with_stable_message_id(tenant: Tenant, clock: FixedClock) -> None:
    message = _send()
    with slots.channel.override({"email": smtp_channel()}):
        worker.run_once("w")
    assert len(mail.outbox) == 1
    assert mail.outbox[0].extra_headers["Message-ID"] == message_id(message.idempotency_key)
    message.refresh_from_db()
    assert message.provider_id == message_id(message.idempotency_key)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (smtplib.SMTPServerDisconnected("끊김"), "retried"),
        (smtplib.SMTPResponseException(451, b"busy"), "retried"),
        (smtplib.SMTPResponseException(550, b"no user"), "dead"),
        (smtplib.SMTPRecipientsRefused({"a@academy.test": (450, b"later")}), "retried"),
        (smtplib.SMTPRecipientsRefused({"a@academy.test": (550, b"no")}), "dead"),
        (TimeoutError("시간 초과"), "retried"),
    ],
)
def test_smtp_error_classes(
    tenant: Tenant, clock: FixedClock, error: Exception, outcome: str
) -> None:
    _send()
    with failing_mail([error]), slots.channel.override({"email": smtp_channel()}):
        tally = worker.run_once("w")
    assert getattr(tally, outcome) == 1


def test_smtp_crash_after_send_is_unknown(tenant: Tenant, clock: FixedClock) -> None:
    """SMTP 는 재조회할 수 없다 — 다시 집힌 행은 다시 보내지 않고 unknown.

    앞 워커는 `sending` 과 같은 저장으로 계정을 고정한 뒤 보내다 죽었다(X04 「기록 해석」) — 빈
    옛 행의 unknown 은 다른 까닭이라 notify-message 벡터 `lookup_unpinned_unknown` 이 본다."""
    message = _send()
    smtp = smtp_channel()
    with transaction.atomic():
        Message.objects.filter(pk=message.pk).update(
            status="sending", adapter=smtp.account.adapter, account_id=smtp.account.id
        )
        Outbox.objects.update(status="sending", locked_until=START)  # 앞 워커가 보내다 죽음
    clock.advance(1)
    with slots.channel.override({"email": smtp}):
        assert worker.run_once("w").unknown == 1
    message.refresh_from_db()
    assert (message.status, message.error) == ("unknown", "재조회 불가: 사람 확인 필요")
    assert mail.outbox == []


@pytest.mark.parametrize(("timeout", "warned"), [(None, ["kit_notify.W001"]), (10, [])])
def test_smtp_without_timeout_is_warned(
    monkeypatch: pytest.MonkeyPatch, timeout: int | None, warned: list[str]
) -> None:
    """멈춘 SMTP 서버에 워커가 끝없이 묶이지 않게 — 시간 한도가 없으면 경고."""
    with scripted_smtp(monkeypatch, timeout=timeout):
        assert [m.id for m in check_smtp_timeout(None)] == warned


def test_smtp_check_ignores_other_backends() -> None:
    assert check_smtp_timeout(None) == []  # 시험 기본은 locmem
    assert check_smtp_tls(None) == []


@pytest.mark.parametrize(
    ("use_tls", "use_ssl", "warned"),
    [(False, False, ["kit_notify.W002"]), (True, False, []), (False, True, [])],
)
def test_smtp_without_tls_is_warned(
    monkeypatch: pytest.MonkeyPatch, use_tls: bool, use_ssl: bool, warned: list[str]
) -> None:
    """SMTP 메일(notify ①·비밀번호 재설정 ②)이 TLS 없이 나가면 경고(core.md 「관문 밖」 SMTP)."""
    with scripted_smtp(monkeypatch, timeout=10, use_tls=use_tls, use_ssl=use_ssl):
        assert [m.id for m in check_smtp_tls(None)] == warned


@pytest.mark.parametrize(("use_tls", "use_ssl"), [(True, False), (False, True)])
def test_smtp_tls_verifies_certificate(
    monkeypatch: pytest.MonkeyPatch, use_tls: bool, use_ssl: bool
) -> None:
    """TLS 를 켜면 인증서와 이름을 검증한다 — 채널 ①·재설정 ② 가 같은 기본 메일러를 쓴다."""
    with scripted_smtp(monkeypatch, timeout=10, use_tls=use_tls, use_ssl=use_ssl):
        backend = smtp_backend(mailer())
        assert backend is not None and (backend.use_tls or backend.use_ssl)
        context = backend.ssl_context
    assert (context.verify_mode, context.check_hostname) == (ssl.CERT_REQUIRED, True)


def test_compat_vector_message_sent_and_failed(tenant: Tenant, fake: FakeChannel) -> None:
    """호환 벡터 `core/events/notify.message.{sent,failed}.json`."""
    names = ("notify.message.sent", "notify.message.failed")
    with event_compat.recording(*names) as seen:
        service.send("hello", to="a@academy.test", vars={"name": "가상"})
        worker.run_once("w")
    event_compat.check("accepted", seen, *names)
    fake.fail = [Rejected("550 없는 주소")]
    with event_compat.recording(*names) as seen:
        service.send("hello", to="b@academy.test", vars={"name": "가상"})
        worker.run_once("w")
    event_compat.check("permanent_error", seen, *names)
