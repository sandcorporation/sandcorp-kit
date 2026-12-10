"""Google 연결·보내기 — ID 토큰 계정 식별, 범위, 계정 유일, 관리자 동의 가름
(spec/modules/mailbox.md 「OAuth」「오류 가름」).

입구 표 칸: 「OAuth 콜백(connect)」 줄의 계정 유일·토큰 봉인·오류 가름(Google), 보내기(Gmail)."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Iterator
from datetime import timedelta

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.provider import ProviderError
from sandcorp_kit.mailbox.providers import FakeProvider
from sandcorp_kit.mailbox.service import ensure_access, send_mime
from sandcorp_kit.mailbox.testing import (
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    Account,
    FakeProviders,
)
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import (
    ADELE,
    DASOM,
    GINA,
    HANBIT,
    RECORDED,
    RETURN_URL,
    callback,
    connect,
    landing,
    start,
)

MANAGE = "mailbox.manage"
CONNECTED = f"{RETURN_URL}?mailbox=connected"
GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
MIME = b"From: gina.lee@example.com\r\nTo: kim@example.com\r\nSubject: a\r\n\r\nb\r\n"


def failed(reason: str) -> str:
    return f"{RETURN_URL}?mailbox=error&reason={reason}"


def live() -> list[MailConnection]:
    return list(MailConnection._base_manager.order_by("pk"))


# --- 공급자 한 겹(DB 없음): ID 토큰 확인 ---


@pytest.fixture
def raw() -> Iterator[tuple[FakeProvider, FakeProviders]]:
    """DB 없이 어댑터를 바로 — 시험 시계·가짜 네트워크만 꽂는다."""
    fakes = FakeProviders(RECORDED, {"adele": ADELE, "gina": GINA})
    with use_clock(FixedClock()), use_network(fakes.network):
        yield FakeProvider({}, account=AccountRef("mailbox.provider", "fake", "d", "d")), fakes


def google_profile(raw: tuple[FakeProvider, FakeProviders], account: str = "gina") -> object:
    provider, fakes = raw
    url = provider.authorize_url(
        "google", redirect_uri="https://x.example/cb", state="s", scopes=["openid"]
    )
    query = fakes.authorize(url, account=account)
    tokens = provider.exchange_code(
        "google", code=query["code"], redirect_uri="https://x.example/cb"
    )
    return provider.profile("google", tokens)


def test_profile_comes_from_the_id_token_alone(raw: tuple[FakeProvider, FakeProviders]) -> None:
    profile = google_profile(raw)
    assert (profile.account_id, profile.address) == (GINA.account_id, GINA.mail)  # type: ignore[attr-defined]
    assert [call.target for call in raw[1].calls] == ["/token"]  # userinfo 를 더 부르지 않는다


def test_issuer_without_scheme_is_accepted(raw: tuple[FakeProvider, FakeProviders]) -> None:
    raw[1].tamper["id_claims"] = {"iss": "accounts.google.com", "aud": [GOOGLE_CLIENT_ID, "x"]}
    assert google_profile(raw).account_id == GINA.account_id  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "tamper",
    [
        {"id_claims": {"aud": "someone-elses-client"}},
        {"id_claims": {"aud": ["a", "b"]}},
        {"id_claims": {"aud": None}},
        {"id_claims": {"iss": "https://evil.example"}},
        {"id_claims": {"iss": None}},
        {"id_claims": {"exp": 1}},
        {"id_claims": {"exp": None}},
        {"id_claims": {"exp": "tomorrow"}},
        {"id_claims": {"sub": None}},
        {"id_claims": {"sub": ""}},
        {"id_claims": {"email": None}},
        {"id_claims": {"email": ""}},
        {"id_token": ""},
        {"id_token": "not-a-jwt"},
        {"id_token": "a.!!!.c"},
        {"id_token": "a.bm90LWpzb24.c"},
        {"id_token": "a.WzFd.c"},
    ],
)
def test_bad_id_token_is_refused(
    raw: tuple[FakeProvider, FakeProviders], tamper: dict[str, object]
) -> None:
    raw[1].tamper.update(tamper)
    with pytest.raises(ProviderError) as caught:
        google_profile(raw)
    assert caught.value.error == "invalid_id_token"


def test_expired_id_token_is_refused_by_the_clock_not_the_wall(
    raw: tuple[FakeProvider, FakeProviders],
) -> None:
    provider, fakes = raw
    url = provider.authorize_url("google", redirect_uri="r", state="s", scopes=["openid"])
    tokens = provider.exchange_code(
        "google", code=fakes.authorize(url, account="gina")["code"], redirect_uri="r"
    )
    at_exp = FixedClock(FixedClock().at + timedelta(seconds=3599))  # exp 와 같은 시각
    with use_clock(at_exp), pytest.raises(ProviderError):
        provider.profile("google", tokens)


def test_missing_google_key_is_a_config_error() -> None:
    adapter = FakeProvider({"GOOGLE_CLIENT_ID": ""}, account=AccountRef("m", "fake", "d", "d"))
    with pytest.raises(KitConfigError):
        adapter.authorize_url("google", redirect_uri="r", state="s", scopes=[])


def test_admin_consent_address_is_microsoft_only(raw: tuple[FakeProvider, FakeProviders]) -> None:
    with pytest.raises(Exception, match="관리자 동의"):
        raw[0].admin_consent_url("google", redirect_uri=RETURN_URL)


# --- 연결 ---


@pytest.mark.django_db
def test_google_connect_saves_the_row_from_the_id_token(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    url = start(manager, provider="google")
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert url.startswith("https://accounts.fake-google.example/o/oauth2/v2/auth?")
    assert query["scope"] == f"openid email {GMAIL_SEND}"
    assert (query["access_type"], query["prompt"]) == ("offline", "consent")
    assert landing(callback(manager, fakes.authorize(url, account="gina"))["Location"]) == CONNECTED
    (row,) = live()
    assert (row.provider, row.address, row.account_id) == ("google", GINA.mail, GINA.account_id)
    assert row.live_account_key == f"google:{GINA.account_id}"
    assert row.status == "connected"
    assert GMAIL_SEND in row.scopes
    assert (row.access_token, row.refresh_token) == (*fakes.access, *fakes.refresh)
    assert [e.target_id for e in AuditEvent.objects.filter(action="mailbox.connected")] == [row.pk]


@pytest.mark.django_db
def test_google_refresh_keeps_the_refresh_token_and_sends_no_scope(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    connect(sites.staff(MANAGE), fakes, "gina", provider="google")
    with with_tenant(sites.hanbit):
        row = MailConnection.objects.get()
        old = (row.access_token, row.refresh_token)
        clock.advance(3600)
        token = ensure_access(row)
        row.refresh_from_db()
    assert token != old[0]
    assert (row.access_token, row.refresh_token) == (token, old[1])
    form = dict(urllib.parse.parse_qsl(fakes.calls[-1].body.decode()))
    assert (form["grant_type"], form["client_id"]) == ("refresh_token", GOOGLE_CLIENT_ID)
    assert "scope" not in form


@pytest.mark.django_db
def test_gmail_send_posts_raw_base64url_and_returns_the_message_id(
    sites: Sites, fakes: FakeProviders
) -> None:
    connect(sites.staff(MANAGE), fakes, "gina", provider="google")
    with with_tenant(sites.hanbit):
        row = MailConnection.objects.get()
        assert send_mime(row, MIME) == "17f0c5a3b2d4e6f8"
    (sent,) = fakes.sent
    assert (sent.mime, sent.provider, sent.account) == (MIME, "google", GINA)
    assert fakes.net.headers_of(-1)["authorization"] == f"Bearer {row.access_token}"


@pytest.mark.django_db
def test_gmail_send_whose_200_reply_cannot_be_read_is_still_a_sent_mail(
    sites: Sites, fakes: FakeProviders
) -> None:
    """보내진 뒤 응답을 못 읽었다고 오류를 올리면 Outbox 가 다시 보낸다 — id 만 모른다."""
    connect(sites.staff(MANAGE), fakes, "gina", provider="google")
    fakes.tamper["send_unreadable_reply"] = True
    with with_tenant(sites.hanbit):
        assert send_mime(MailConnection.objects.get(), MIME) is None
    assert len(fakes.sent) == 1


# --- 실패 이유 ---


@pytest.mark.django_db
def test_google_cancel_is_cancelled(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    url = start(manager, provider="google")
    answer = callback(manager, fakes.authorize(url, account="gina", deny=True))
    assert landing(answer["Location"]) == failed("cancelled")
    assert live() == []


@pytest.mark.django_db
def test_google_scope_unchecked_is_scope_missing(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager, provider="google"), account="gina")
    fakes.tamper["token_scope"] = "openid https://www.googleapis.com/auth/userinfo.email"
    assert landing(callback(manager, query)["Location"]) == failed("scope_missing")
    assert live() == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "tamper",
    [
        {"token_error": 400},
        {"token_error": 503},
        {"network_down": True},
        {"id_claims": {"aud": "someone-elses-client"}},
        {"id_claims": {"exp": 1}},
        {"id_token": "not-a-jwt"},
    ],
)
def test_google_exchange_or_id_token_failure_is_provider_error(
    sites: Sites, fakes: FakeProviders, tamper: dict[str, object]
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager, provider="google"), account="gina")
    fakes.tamper.update(tamper)
    assert landing(callback(manager, query)["Location"]) == failed("provider_error")
    assert live() == []


@pytest.mark.django_db
def test_google_state_is_bound_like_microsoft(sites: Sites, fakes: FakeProviders) -> None:
    query = fakes.authorize(start(sites.staff(MANAGE), provider="google"), account="gina")
    other = sites.staff(MANAGE, name="lee")
    assert landing(callback(other, query)["Location"]) == failed("state_mismatch")
    assert live() == []


# --- 관리자 동의 ---


@pytest.mark.django_db
@pytest.mark.parametrize("error", ["access_denied", "consent_required", "invalid_request"])
@pytest.mark.parametrize("code", ["65001", "90094"])
def test_admin_consent_is_told_apart_before_access_denied(
    sites: Sites, fakes: FakeProviders, code: str, error: str
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele", admin_consent=code, error=error)
    answer = landing(callback(manager, query)["Location"])
    base, _, rest = answer.partition("?")
    outcome = dict(urllib.parse.parse_qsl(rest))
    assert base == RETURN_URL
    assert (outcome["mailbox"], outcome["reason"]) == ("error", "admin_consent_required")
    consent = urllib.parse.urlsplit(outcome["consent_url"])
    assert f"{consent.scheme}://{consent.netloc}{consent.path}" == (
        "https://login.fake-microsoft.example/organizations/v2.0/adminconsent"
    )
    asked = dict(urllib.parse.parse_qsl(consent.query))
    assert asked["redirect_uri"] == RETURN_URL
    assert asked["client_id"] == "00000000-0000-0000-0000-000000000001"
    assert asked["scope"] == "https://graph.microsoft.com/.default"
    assert "secret" not in outcome["consent_url"]
    assert live() == []


@pytest.mark.django_db
def test_admin_consent_text_on_google_is_not_admin_consent(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager, provider="google"), account="gina", deny=True)
    query["error_description"] = "AADSTS65001: not a google message"
    assert landing(callback(manager, query)["Location"]) == failed("cancelled")


@pytest.mark.django_db
def test_admin_consent_answer_still_needs_a_valid_state(sites: Sites, fakes: FakeProviders) -> None:
    manager = sites.staff(MANAGE)
    query = fakes.authorize(start(manager), account="adele", admin_consent="65001")
    answer = landing(callback(manager, {**query, "state": "x.y"})["Location"])
    assert answer == failed("state_mismatch")
    assert "consent_url" not in answer


# --- 계정 유일 ---


@pytest.mark.django_db
@pytest.mark.parametrize(("provider", "account"), [("microsoft", "adele"), ("google", "gina")])
def test_account_of_another_tenant_is_taken_with_a_security_record(
    sites: Sites, fakes: FakeProviders, provider: str, account: str
) -> None:
    other = sites.staff(MANAGE, tenant=sites.dasom)
    assert landing(connect(other, fakes, account, DASOM, provider)["Location"]) == CONNECTED
    assert landing(
        connect(sites.staff(MANAGE), fakes, account, provider=provider)["Location"]
    ) == failed("account_taken")
    assert [row.tenant_id for row in live()] == [sites.dasom.pk]
    (event,) = AuditEvent.objects.filter(action="mailbox.account_taken")
    assert (event.kind, event.result, event.tenant_id) == ("security", "denied", sites.hanbit.pk)
    assert event.meta == {"reason": "other_tenant", "provider": provider}


@pytest.mark.django_db
def test_same_account_in_the_same_tenant_is_already_connected(
    sites: Sites, fakes: FakeProviders
) -> None:
    manager = sites.staff(MANAGE)
    assert landing(connect(manager, fakes, "gina", provider="google")["Location"]) == CONNECTED
    answer = connect(manager, fakes, "gina", provider="google")
    assert landing(answer["Location"]) == failed("already_connected")
    assert len(live()) == 1


@pytest.mark.django_db
def test_same_id_under_two_providers_is_two_accounts(sites: Sites, fakes: FakeProviders) -> None:
    """키가 `<공급자>:<account_id>` 라 공급자가 다르면 같은 문자열도 따로다."""
    manager = sites.staff(MANAGE)
    fakes.accounts["clash"] = Account(ADELE.account_id, "clash@example.com")
    assert landing(connect(manager, fakes, "adele")["Location"]) == CONNECTED
    assert landing(connect(manager, fakes, "clash", provider="google")["Location"]) == CONNECTED
    assert sorted(row.live_account_key or "" for row in live()) == [
        f"google:{ADELE.account_id}",
        f"microsoft:{ADELE.account_id}",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(("provider", "account"), [("microsoft", "adele"), ("google", "gina")])
@pytest.mark.parametrize("same_tenant", [True, False])
def test_disconnected_row_does_not_block_the_account(
    sites: Sites, fakes: FakeProviders, provider: str, account: str, same_tenant: bool
) -> None:
    first = sites.staff(MANAGE, tenant=sites.dasom)
    assert landing(connect(first, fakes, account, DASOM, provider)["Location"]) == CONNECTED
    # 끊기(G03)가 하는 일 — 줄은 남고 키만 비운다.
    MailConnection._base_manager.update(status="disconnected", live_account_key=None)
    again = first if same_tenant else sites.staff(MANAGE)
    headers = DASOM if same_tenant else HANBIT
    assert landing(connect(again, fakes, account, headers, provider)["Location"]) == CONNECTED
    assert sorted(row.status for row in live()) == ["connected", "disconnected"]
    # 이제 살아 있는 줄이 계정을 잡는다.
    third = sites.staff(MANAGE, name="lee")
    expected = failed("account_taken" if same_tenant else "already_connected")
    assert landing(connect(third, fakes, account, provider=provider)["Location"]) == expected


# --- 비밀 ---


@pytest.mark.django_db
def test_google_secrets_do_not_leak(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    answer = connect(sites.staff(MANAGE), fakes, "gina", provider="google")
    with with_tenant(sites.hanbit):
        row = MailConnection.objects.get()
        clock.advance(3600)
        ensure_access(row)
        send_mime(row, MIME)
        row.refresh_from_db()
        shown = [repr(row), str(row)]
    secrets = {
        GOOGLE_CLIENT_SECRET,
        row.access_token,
        row.refresh_token,
        *fakes.access,
        *fakes.refresh,
    }
    audit = json.dumps(list(AuditEvent.objects.values_list("meta", "changes")), default=str)
    outbox = json.dumps(list(Outbox.objects.values_list("payload", flat=True)), default=str)
    seen = [caplog.text, audit, outbox, answer["Location"], *shown]
    for secret in secrets:
        assert secret
        assert all(secret not in text for text in seen), secret
