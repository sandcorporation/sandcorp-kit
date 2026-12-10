"""오류 가름 표 줄마다 — 전이·신호·감사가 한 번, 상태 그대로인 갈래, 401 강제 갱신
(spec/modules/mailbox.md 「오류 가름」「토큰 갱신」).

입구 표 칸: 「ensure_access」(갱신 잠금 안 다시 읽기·오류 가름)·「보내기·조회」(오류 가름 표)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.db import transaction

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NeedsHuman, NotFound, NotPermitted, Rejected, Transient
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.service import ensure_access, send_mime
from sandcorp_kit.mailbox.signals import connection_invalidated
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import connect

pytestmark = pytest.mark.django_db

MIME = b"From: a@example.com\r\nTo: kim@example.com\r\nSubject: a\r\n\r\nb\r\n"
BOTH = [("microsoft", "adele"), ("google", "gina")]


@pytest.fixture
def signals() -> Iterator[list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def receive(sender: object, **kwargs: Any) -> None:
        seen.append({"status": kwargs["connection"].status, "reason": kwargs["reason"]})

    connection_invalidated.connect(receive, weak=False)
    yield seen
    connection_invalidated.disconnect(receive)


def open_line(sites: Sites, fakes: FakeProviders, provider: str, account: str) -> MailConnection:
    connect(sites.staff("mailbox.manage"), fakes, account, provider=provider)
    with with_tenant(sites.hanbit):
        return MailConnection.objects.get()


def stale(clock: FixedClock) -> None:
    clock.advance(3600)  # 접근 토큰 만료


def state_of() -> tuple[str, str]:
    row = MailConnection._base_manager.get()
    return row.status, row.reason


def invalidations() -> int:
    return AuditEvent.objects.filter(action="mailbox.invalidated").count()


# --- needs_reconnect 로 가는 갈래 ---


@pytest.mark.parametrize(("provider", "account"), BOTH)
@pytest.mark.parametrize("code", ["invalid_grant", "consent_required", "AADSTS65001"])
def test_refresh_refused_for_consent_marks_invalid_once_and_stops_calling(
    sites: Sites,
    fakes: FakeProviders,
    clock: FixedClock,
    signals: list[dict[str, Any]],
    provider: str,
    account: str,
    code: str,
) -> None:
    line = open_line(sites, fakes, provider, account)
    stale(clock)
    fakes.tamper["token_error_code"] = code
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted) as caught:
        ensure_access(line)
    assert caught.value.code == "mailbox_reconnect_needed"
    assert state_of() == ("needs_reconnect", code)
    assert signals == [{"status": "needs_reconnect", "reason": code}]
    assert invalidations() == 1
    assert line.status == "needs_reconnect"  # 부른 쪽의 줄 객체도 새 상태
    before = len(fakes.calls)
    with with_tenant(sites.hanbit):
        for call in (ensure_access, lambda row: send_mime(row, MIME)):
            with pytest.raises(NotPermitted) as again:
                call(line)
            assert again.value.code == "mailbox_reconnect_needed"
    assert len(fakes.calls) == before  # 이후 호출은 나가지 않는다
    assert len(signals) == 1
    assert invalidations() == 1


def test_stale_copy_does_not_mark_or_signal_twice(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, signals: list[dict[str, Any]]
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    with with_tenant(sites.hanbit):
        other = MailConnection.objects.get()
    stale(clock)
    fakes.tamper["token_error"] = 400
    with with_tenant(sites.hanbit):
        with pytest.raises(NotPermitted):
            ensure_access(line)
        before = len(fakes.calls)
        # 아직 connected 로 알고 있는 다른 복사본 — 잠금 안에서 다시 읽어 공급자를 부르지 않는다.
        assert other.status == "connected"
        with pytest.raises(NotPermitted):
            ensure_access(other)
    assert len(fakes.calls) == before
    assert len(signals) == 1
    assert invalidations() == 1


def test_scope_missing_in_the_refresh_answer_marks_invalid(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, signals: list[dict[str, Any]]
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    stale(clock)
    fakes.tamper["token_scope"] = "openid https://graph.microsoft.com/User.Read"
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted):
        ensure_access(line)
    assert state_of() == ("needs_reconnect", "scope_missing")
    assert len(signals) == 1


def test_graph_403_marks_invalid_and_the_mail_is_not_sent(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]]
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    fakes.tamper["send_status"] = 403
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted) as caught:
        send_mime(line, MIME)
    assert caught.value.code == "mailbox_reconnect_needed"
    assert state_of() == ("needs_reconnect", "forbidden")
    assert fakes.sent == []
    assert len(signals) == 1


@pytest.mark.parametrize(
    "code", ["ErrorAccessDenied", "Authorization_RequestDenied", "ErrorInsufficientPermissions"]
)
def test_graph_403_of_a_consent_code_marks_invalid_on_send(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]], code: str
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    fakes.tamper.update(send_status=403, graph_code=code)
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted):
        send_mime(line, MIME)
    assert state_of() == ("needs_reconnect", "forbidden")
    assert len(signals) == 1


@pytest.mark.parametrize("code", ["ErrorSendAsDenied", "ErrorQuotaExceeded", "SomethingElse"])
def test_graph_403_of_another_code_is_rejected_and_keeps_the_state(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]], code: str
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    fakes.tamper.update(send_status=403, graph_code=code)
    with with_tenant(sites.hanbit), pytest.raises(Rejected) as caught:
        send_mime(line, MIME)
    assert caught.value.code == "mailbox_bad_request"
    assert state_of() == ("connected", "")  # 이 요청만의 거부라 줄은 그대로
    assert signals == [] and fakes.sent == []


def test_gmail_403_domain_policy_marks_invalid(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]]
) -> None:
    line = open_line(sites, fakes, "google", "gina")
    fakes.tamper.update(send_status=403, send_reason="domainPolicy")
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted):
        send_mime(line, MIME)
    assert state_of() == ("needs_reconnect", "domain_policy")
    assert len(signals) == 1


# --- 401: 강제 갱신 한 번 ---


@pytest.mark.parametrize(("provider", "account"), BOTH)
def test_401_forces_one_refresh_and_retries_the_same_call(
    sites: Sites, fakes: FakeProviders, provider: str, account: str
) -> None:
    line = open_line(sites, fakes, provider, account)
    old = line.access_token
    before = fakes.token_calls
    fakes.tamper["send_status"] = 401
    with with_tenant(sites.hanbit):
        send_mime(line, MIME)
        assert MailConnection.objects.get().access_token != old
    assert fakes.token_calls == before + 1
    assert len(fakes.sent) == 1
    assert state_of() == ("connected", "")


@pytest.mark.parametrize(("provider", "account"), BOTH)
def test_401_after_the_forced_refresh_marks_invalid_unauthorized(
    sites: Sites,
    fakes: FakeProviders,
    signals: list[dict[str, Any]],
    provider: str,
    account: str,
) -> None:
    line = open_line(sites, fakes, provider, account)
    before = fakes.token_calls
    fakes.tamper["send_status"] = [401, 401]
    with with_tenant(sites.hanbit), pytest.raises(NotPermitted) as caught:
        send_mime(line, MIME)
    assert caught.value.code == "mailbox_reconnect_needed"
    assert fakes.token_calls == before + 1  # 강제 갱신은 한 번뿐
    assert fakes.sent == []
    assert state_of() == ("needs_reconnect", "unauthorized")
    assert signals == [{"status": "needs_reconnect", "reason": "unauthorized"}]


def test_forced_refresh_refused_for_consent_marks_invalid(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]]
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    fakes.tamper["send_status"] = 401
    with with_tenant(sites.hanbit):
        # 첫 호출은 401, 이어지는 강제 갱신은 동의 철회로 거절된다.
        original = fakes._send_handler

        def refuse_refresh(request: Any) -> Any:
            fakes.tamper["token_error_code"] = "invalid_grant"
            return original(request)

        fakes.net.route("https://graph.fake-microsoft.example/v1.0/me/sendMail", refuse_refresh)
        with pytest.raises(NotPermitted):
            send_mime(line, MIME)
    assert state_of() == ("needs_reconnect", "invalid_grant")
    assert len(signals) == 1


# --- 상태 그대로인 갈래 ---


@pytest.mark.parametrize(("provider", "account"), BOTH)
@pytest.mark.parametrize("status", [429, 500, 503])
def test_busy_provider_on_send_is_transient_with_retry_after_and_keeps_state(
    sites: Sites,
    fakes: FakeProviders,
    signals: list[dict[str, Any]],
    provider: str,
    account: str,
    status: int,
) -> None:
    line = open_line(sites, fakes, provider, account)
    fakes.tamper.update(send_status=status, retry_after=30)
    with with_tenant(sites.hanbit), pytest.raises(Transient) as caught:
        send_mime(line, MIME)
    assert (caught.value.code, caught.value.retry_after) == ("mailbox_unavailable", 30)
    assert state_of() == ("connected", "")
    assert signals == []


@pytest.mark.parametrize("reason", ["rateLimitExceeded", "userRateLimitExceeded"])
def test_gmail_rate_limit_403_is_transient_not_invalid(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]], reason: str
) -> None:
    line = open_line(sites, fakes, "google", "gina")
    fakes.tamper.update(send_status=403, send_reason=reason, retry_after=7)
    with with_tenant(sites.hanbit), pytest.raises(Transient) as caught:
        send_mime(line, MIME)
    assert caught.value.retry_after == 7
    assert state_of() == ("connected", "")
    assert signals == []


@pytest.mark.parametrize(("provider", "account"), BOTH)
@pytest.mark.parametrize("status", [429, 503])
def test_busy_token_endpoint_is_transient_and_keeps_state(
    sites: Sites,
    fakes: FakeProviders,
    clock: FixedClock,
    signals: list[dict[str, Any]],
    provider: str,
    account: str,
    status: int,
) -> None:
    line = open_line(sites, fakes, provider, account)
    stale(clock)
    fakes.tamper.update(token_error=status, retry_after=12)
    with with_tenant(sites.hanbit), pytest.raises(Transient) as caught:
        ensure_access(line)
    assert (caught.value.code, caught.value.retry_after) == ("mailbox_unavailable", 12)
    assert state_of() == ("connected", "")
    assert signals == []
    with with_tenant(sites.hanbit):  # 다음 호출은 갱신에 성공한다
        assert ensure_access(line)


@pytest.mark.parametrize(("provider", "account"), BOTH)
def test_unreachable_provider_before_the_request_is_transient(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, provider: str, account: str
) -> None:
    line = open_line(sites, fakes, provider, account)
    fakes.tamper["network_down"] = True
    with with_tenant(sites.hanbit), pytest.raises(Transient) as caught:
        send_mime(line, MIME)
    assert caught.value.code == "mailbox_unavailable"
    stale(clock)
    fakes.tamper["network_down"] = True
    with with_tenant(sites.hanbit), pytest.raises(Transient) as refreshing:
        ensure_access(line)
    assert refreshing.value.code == "mailbox_unavailable"
    assert state_of() == ("connected", "")


@pytest.mark.parametrize(("provider", "account"), BOTH)
def test_cut_off_after_the_request_is_unknown_and_keeps_state(
    sites: Sites, fakes: FakeProviders, provider: str, account: str
) -> None:
    line = open_line(sites, fakes, provider, account)
    fakes.tamper["send_fail"] = True
    with with_tenant(sites.hanbit), pytest.raises(NeedsHuman) as caught:
        send_mime(line, MIME)
    assert caught.value.code == "mailbox_send_unknown"
    assert state_of() == ("connected", "")


@pytest.mark.parametrize(("provider", "account"), BOTH)
def test_other_4xx_is_rejected_and_keeps_state(
    sites: Sites,
    fakes: FakeProviders,
    clock: FixedClock,
    signals: list[dict[str, Any]],
    provider: str,
    account: str,
) -> None:
    line = open_line(sites, fakes, provider, account)
    fakes.tamper["send_status"] = 400
    with with_tenant(sites.hanbit), pytest.raises(Rejected) as caught:
        send_mime(line, MIME)
    assert caught.value.code == "mailbox_bad_request"
    stale(clock)
    fakes.tamper["token_error"] = 401  # 클라이언트 키가 틀린 토큰 끝점 — 연결이 무효인 것이 아니다
    with with_tenant(sites.hanbit), pytest.raises(Rejected):
        ensure_access(line)
    assert state_of() == ("connected", "")
    assert signals == []


def test_gmail_403_with_another_reason_is_rejected(
    sites: Sites, fakes: FakeProviders, signals: list[dict[str, Any]]
) -> None:
    line = open_line(sites, fakes, "google", "gina")
    fakes.tamper.update(send_status=403, send_reason="forbidden")
    with with_tenant(sites.hanbit), pytest.raises(Rejected):
        send_mime(line, MIME)
    assert state_of() == ("connected", "")
    assert signals == []


# --- 갱신 잠금 안 다시 읽기·같은 트랜잭션 ---


def test_a_copy_that_was_refreshed_elsewhere_is_reread_not_refreshed_again(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    with with_tenant(sites.hanbit):
        other = MailConnection.objects.get()
    stale(clock)
    before = fakes.token_calls
    with with_tenant(sites.hanbit):
        first = ensure_access(line)
        # `other` 는 만료된 토큰을 들고 있지만 잠금 안에서 다시 읽어 새 토큰을 쓴다.
        assert ensure_access(other) == first
    assert fakes.token_calls == before + 1
    assert other.access_token == first
    assert other.access_expires_at == clock.at + timedelta(seconds=3599)


def test_refresh_rotation_is_written_with_the_access_token_or_not_at_all(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    old = (line.access_token, line.refresh_token)
    stale(clock)

    class Abort(Exception):
        pass

    with with_tenant(sites.hanbit), pytest.raises(Abort), transaction.atomic():
        ensure_access(line)
        raise Abort  # 바깥 트랜잭션이 되돌아가면 새 갱신 토큰도 같이 없다
    saved = MailConnection._base_manager.get()
    assert (saved.access_token, saved.refresh_token) == old


def test_connection_of_another_tenant_makes_no_call(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    line = open_line(sites, fakes, "microsoft", "adele")
    stale(clock)
    before = len(fakes.calls)
    with with_tenant(sites.dasom):
        for call in (ensure_access, lambda row: send_mime(row, MIME)):
            with pytest.raises(NotFound):
                call(line)
    assert len(fakes.calls) == before
