"""`kit_auth` 로그아웃 — 로그인 제공자의 세션도 끝낸다(OIDC RP-Initiated Logout, #377).

spec/modules/auth.md 「로그아웃과 제공자 세션」 표의 줄마다 시험 하나 이상: `test_row_*`.
"""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.checks import Error
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import checks, end_session, session, social
from sandcorp_kit.auth.crypto import encrypt
from sandcorp_kit.auth.discovery import clear_discovery_cache
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ExternalIdentity, TotpDevice
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.auth.totp import code_at, new_totp_secret, step_of
from sandcorp_kit.core.clock import FixedClock, now, use_clock

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db
ISSUER = "https://idp.example.test"
CLIENT_ID = "demo-company"
BACK = "https://app.example.test/signed-out/"  # 끝 슬래시까지 글자 그대로 나가야 한다
END = ISSUER + "/oauth/logout"
PASSWORD = "correct-horse-battery"
LOGOUT = "/kit/auth/logout/"


def auth(**extra: object) -> dict[str, object]:
    return {"SANDCORP_KIT": {"AUTH": {"KEY_ENCRYPTION_KEY": "test-key", **extra}}}


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def idp(clock: FixedClock) -> Iterator[FakeOidcIssuer]:
    issuer = FakeOidcIssuer(ISSUER, CLIENT_ID, "demo-secret")
    issuer.end_session_endpoint = END
    clear_jwks_caches()
    clear_discovery_cache()
    providers = {"company": issuer.config(post_logout_redirect_uri=BACK)}
    with use_network(issuer.network), override_settings(**auth(PROVIDERS=providers)):
        yield issuer
    clear_jwks_caches()
    clear_discovery_cache()


@pytest.fixture
def kim() -> User:
    user = User.objects.create_user("kim", "kim@example.test", PASSWORD)
    link_identity(user, "company", "u-kim", ISSUER)
    return user


def link_identity(user: User, provider: str, sub: str, issuer: str) -> None:
    ExternalIdentity.objects.create(
        user=user, provider=provider, provider_sub=sub, issuer=issuer, linked_at=now()
    )


def oidc_login(
    client: Client, idp: FakeOidcIssuer, sub: str = "u-kim", name: str = "company"
) -> "Response":
    start = client.get(f"/kit/auth/social/{name}/start/")
    assert start.status_code == 302, start.content
    return client.get(
        f"/kit/auth/social/{name}/callback/", idp.authorize(start["Location"], sub=sub)
    )


def password_login(client: Client, username: str = "kim") -> None:
    body = {"username": username, "password": PASSWORD}
    response = client.post("/kit/auth/login/", body, content_type="application/json")
    assert response.status_code == 200, response.content


def token_of(client: Client) -> str | None:
    value = client.session.get(session.ID_TOKEN)
    return None if value is None else str(value)


def signed_in(client: Client) -> bool:
    return client.get("/kit/auth/session/").status_code == 200


def query_of(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query, keep_blank_values=True)


def discovery_calls(idp: FakeOidcIssuer) -> list[str]:
    return [c.target for c in idp.calls if c.target.endswith("/.well-known/openid-configuration")]


def ended(response: "Response") -> str:
    """200 과 `end_session_url` 하나 — 주소를 돌려준다."""
    assert response.status_code == 200, response.content
    assert response["Cache-Control"] == "no-store"
    body = response.json()
    assert list(body) == ["end_session_url"]
    return str(body["end_session_url"])


def only_app_logout(response: "Response") -> None:
    assert response.status_code == 204 and not response.content
    assert response["Cache-Control"] == "no-store"


# ── 표의 줄 ────────────────────────────────────────────────────────────────────


def test_row_endpoint_with_token(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    assert oidc_login(client, idp).json() == {"status": "ok", "provider": "company"}
    token = token_of(client)
    assert token and token.count(".") == 2
    assert client.session[session.METHOD] == "social:company"
    old_key = client.session.session_key

    url = ended(client.post(LOGOUT))

    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == END
    assert query_of(url) == {
        "id_token_hint": [token],
        "client_id": [CLIENT_ID],
        "post_logout_redirect_uri": [BACK],
    }
    assert not signed_in(client)  # 앱 세션은 이미 끝났다
    assert not Session.objects.filter(pk=old_key).exists()
    assert token_of(client) is None


def test_row_endpoint_legacy_session_without_token(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    oidc_login(client, idp)
    stored = client.session
    del stored[session.ID_TOKEN], stored[session.METHOD]  # 이 기능 전에 로그인한 세션
    stored.save()

    url = ended(client.post(LOGOUT))

    assert query_of(url) == {"client_id": [CLIENT_ID], "post_logout_redirect_uri": [BACK]}
    assert not signed_in(client)


def test_row_endpoint_missing(kim: User, idp: FakeOidcIssuer) -> None:
    idp.end_session_endpoint = None
    client = Client()
    oidc_login(client, idp)
    only_app_logout(client.post(LOGOUT))
    assert not signed_in(client)


def test_row_discovery_failed(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    oidc_login(client, idp)
    idp.tamper["network_down"] = True
    only_app_logout(client.post(LOGOUT))
    assert not signed_in(client)
    assert token_of(client) is None


def test_row_not_configured(kim: User, idp: FakeOidcIssuer) -> None:
    plain = idp.config()  # 돌아올 주소가 없다 — 전과 완전히 같다
    with override_settings(**auth(PROVIDERS={"company": plain})):
        client = Client()
        oidc_login(client, idp)
        assert token_of(client) is None  # 세션에 토큰을 두지도 않는다
        response = client.post(LOGOUT)
    assert response.status_code == 204 and not response.content
    assert not discovery_calls(idp)  # 발견 문서도 받지 않는다
    assert not signed_in(client)


def test_row_password_login(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    password_login(client)
    assert client.session[session.METHOD] == "password"
    only_app_logout(client.post(LOGOUT))  # 이어진 제공자가 하나여도 가려 보내지 않는다
    assert not discovery_calls(idp)
    assert not signed_in(client)


# ── 주소 만들기 ────────────────────────────────────────────────────────────────


def test_existing_query_of_endpoint_is_kept_as_is(kim: User, idp: FakeOidcIssuer) -> None:
    idp.end_session_endpoint = END + "?tenant=a%20b&ui_locales=ko"
    client = Client()
    oidc_login(client, idp)
    url = ended(client.post(LOGOUT))
    assert url.startswith(END + "?tenant=a%20b&ui_locales=ko&id_token_hint=")
    assert query_of(url)["tenant"] == ["a b"]


def test_redirect_uri_is_sent_verbatim_and_request_cannot_change_it(
    kim: User, idp: FakeOidcIssuer
) -> None:
    literal = "https://app.example.test/out/?next=%2Fa%20b&x=1"
    providers = {"company": idp.config(post_logout_redirect_uri=literal)}
    with override_settings(**auth(PROVIDERS=providers)):
        client = Client()
        oidc_login(client, idp)
        evil = "https://evil.example.test/"
        url = ended(
            client.post(
                f"{LOGOUT}?post_logout_redirect_uri={evil}&client_id=x",
                {"post_logout_redirect_uri": evil, "id_token_hint": "x"},
                content_type="application/json",
            )
        )
    assert query_of(url)["post_logout_redirect_uri"] == [literal]
    assert query_of(url)["client_id"] == [CLIENT_ID]
    assert evil not in url


@pytest.mark.parametrize(
    "value",
    [
        123,
        ["https://idp.example.test/x"],
        "http://idp.example.test/x",
        "/relative",
        "not a url",
        "",
    ],
    ids=["int", "list", "http", "relative", "garbage", "empty"],
)
def test_bad_endpoint_value_means_none_and_never_blocks_login(
    kim: User, idp: FakeOidcIssuer, value: object
) -> None:
    idp.tamper["discovery"] = {"end_session_endpoint": value}
    with override_settings(
        **auth(PROVIDERS={"company": idp.config(discover=True, post_logout_redirect_uri=BACK)})
    ):
        client = Client()
        assert oidc_login(client, idp).status_code == 200  # 로그인은 막히지 않는다
        only_app_logout(client.post(LOGOUT))
    assert not signed_in(client)


def test_http_endpoint_is_allowed_only_for_outbound_allow_origins(
    kim: User, idp: FakeOidcIssuer
) -> None:
    http_end = "http://idp.example.test/oauth/logout"
    idp.end_session_endpoint = http_end
    client = Client()
    oidc_login(client, idp)
    only_app_logout(client.post(LOGOUT))
    clear_discovery_cache()
    settings = {
        "AUTH": {"PROVIDERS": {"company": idp.config(post_logout_redirect_uri=BACK)}},
        "OUTBOUND": {"ALLOW": ["http://idp.example.test"]},
    }
    with override_settings(SANDCORP_KIT=settings):
        other = Client()
        oidc_login(other, idp)
        assert ended(other.post(LOGOUT)).startswith(http_end + "?")


# ── 토큰이 남는 자리 ───────────────────────────────────────────────────────────


def confirmed_totp(user: User) -> str:
    secret = new_totp_secret()
    TotpDevice.objects.create(
        user_id=user.pk, secret_encrypted=encrypt(secret.encode()), confirmed=True, last_step=-1
    )
    return secret


def test_totp_login_keeps_token_only_after_the_second_step(
    kim: User, idp: FakeOidcIssuer, clock: FixedClock
) -> None:
    secret = confirmed_totp(kim)
    client = Client()
    assert oidc_login(client, idp).json() == {"status": "totp_required", "provider": "company"}
    assert token_of(client) is None and not signed_in(client)  # 로그인이 끝난 세션이 아니다
    code = code_at(secret, step_of(clock.now()))
    response = client.post("/kit/auth/login/totp/", {"code": code}, content_type="application/json")
    assert response.status_code == 200
    token = token_of(client)
    assert token
    assert query_of(ended(client.post(LOGOUT)))["id_token_hint"] == [token]


def test_abandoned_totp_wait_leaves_no_token(
    kim: User, idp: FakeOidcIssuer, clock: FixedClock
) -> None:
    secret = confirmed_totp(kim)
    client = Client()
    oidc_login(client, idp)
    clock.advance(session_pending_ttl() + 1)
    code = code_at(secret, step_of(clock.now()))
    response = client.post("/kit/auth/login/totp/", {"code": code}, content_type="application/json")
    assert response.status_code == 401
    assert token_of(client) is None
    assert "eyJ" not in str(dict(client.session.items()))  # 대기 표시에도 남지 않는다


def test_new_login_replaces_a_waiting_totp_token(kim: User, idp: FakeOidcIssuer) -> None:
    confirmed_totp(kim)
    other = User.objects.create_user("lee", "lee@example.test", PASSWORD)
    client = Client()
    oidc_login(client, idp)  # kim 의 TOTP 대기 — 토큰은 대기 표시 안에만
    password_login(client, "lee")  # 다른 사람으로 로그인이 끝났다
    assert token_of(client) is None
    assert "eyJ" not in str(dict(client.session.items()))
    assert client.session[session.METHOD] == "password"
    assert client.get("/kit/auth/session/").json()["user"] == str(other.pk)


def test_login_cycles_the_session_key_and_keeps_the_matching_token(
    kim: User, idp: FakeOidcIssuer
) -> None:
    client = Client()
    start = client.get("/kit/auth/social/company/start/")
    before = client.session.session_key
    client.get("/kit/auth/social/company/callback/", idp.authorize(start["Location"], sub="u-kim"))
    first = token_of(client)
    assert client.session.session_key != before  # 로그인이 세션 키를 바꿨다
    assert first and not Session.objects.filter(pk=before).exists()
    oidc_login(client, idp)  # 같은 사람이 다시 — 세션 데이터가 이어지지만 토큰은 새 로그인 것이다
    second = token_of(client)
    assert second and second != first
    assert query_of(ended(client.post(LOGOUT)))["id_token_hint"] == [second]


def test_password_relogin_drops_the_old_token(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    oidc_login(client, idp)
    password_login(client)  # 같은 사람 — 세션 데이터가 이어지지만 토큰은 이 로그인 것이 아니다
    assert token_of(client) is None
    only_app_logout(client.post(LOGOUT))


def test_login_as_someone_else_replaces_the_token(kim: User, idp: FakeOidcIssuer) -> None:
    lee = User.objects.create_user("lee", "lee@example.test", PASSWORD)
    link_identity(lee, "company", "u-lee", ISSUER)
    client = Client()
    oidc_login(client, idp, sub="u-kim")
    kim_token = token_of(client)
    oidc_login(client, idp, sub="u-lee")
    lee_token = token_of(client)
    assert lee_token and lee_token != kim_token
    assert client.get("/kit/auth/session/").json()["user"] == str(lee.pk)
    assert query_of(ended(client.post(LOGOUT)))["id_token_hint"] == [lee_token]


def test_failed_logins_leave_no_token(kim: User, idp: FakeOidcIssuer) -> None:
    unlinked = Client()
    assert oidc_login(unlinked, idp, sub="u-nobody").status_code == 401
    assert token_of(unlinked) is None and not signed_in(unlinked)

    forged = Client()
    start = forged.get("/kit/auth/social/company/start/")
    query = idp.authorize(start["Location"], sub="u-kim") | {"state": "forged"}
    assert forged.get("/kit/auth/social/company/callback/", query).status_code == 400
    assert token_of(forged) is None

    tampered = Client()
    idp.tamper["bad_signature"] = True  # 검증을 못 넘은 토큰은 둘 수 없다
    assert oidc_login(tampered, idp).status_code == 400
    assert token_of(tampered) is None and not signed_in(tampered)

    kim.is_active = False
    kim.save(update_fields=["is_active"])
    inactive = Client()
    assert oidc_login(inactive, idp).status_code == 401
    assert token_of(inactive) is None


def test_link_keeps_the_login_token_and_never_stores_the_linked_one(
    kim: User, idp: FakeOidcIssuer
) -> None:
    other = FakeOidcIssuer("https://other.example.test", "client-2", "secret-2", net=idp.net)
    other.end_session_endpoint = "https://other.example.test/logout"
    providers = {
        "company": idp.config(post_logout_redirect_uri=BACK),
        "partner": other.config(post_logout_redirect_uri=BACK),
    }
    with override_settings(**auth(PROVIDERS=providers)):
        linking = Client()
        oidc_login(linking, idp)
        token = token_of(linking)
        start = linking.get("/kit/auth/social/partner/start/", {"intent": "link"})
        callback = other.authorize(start["Location"], sub="p-kim")
        result = linking.get("/kit/auth/social/partner/callback/", callback)
        assert result.json() == {"status": "linked", "provider": "partner"}
        assert token_of(linking) == token  # 연결로 받은 토큰은 두지 않고, 로그인 토큰은 그대로
        assert linking.session[session.METHOD] == "social:company"

        by_password = Client()
        password_login(by_password)
        start = by_password.get("/kit/auth/social/partner/start/", {"intent": "link"})
        by_password.get(
            "/kit/auth/social/partner/callback/", other.authorize(start["Location"], sub="p-kim")
        )
        assert token_of(by_password) is None
        only_app_logout(by_password.post(LOGOUT))


# ── 이 기능 전에 로그인한 세션 ─────────────────────────────────────────────────


def legacy(client: Client) -> None:
    stored = client.session
    for key in (session.ID_TOKEN, session.METHOD):
        stored.pop(key, None)
    stored.save()


def two_enabled(idp: FakeOidcIssuer) -> dict[str, dict[str, object]]:
    second = FakeOidcIssuer("https://other.example.test", "client-2", "secret-2", net=idp.net)
    second.end_session_endpoint = "https://other.example.test/logout"
    return {
        "company": idp.config(post_logout_redirect_uri=BACK),
        "partner": second.config(post_logout_redirect_uri=BACK),
    }


def test_legacy_session_needs_exactly_one_enabled_linked_provider(
    kim: User, idp: FakeOidcIssuer
) -> None:
    providers = two_enabled(idp)
    with override_settings(**auth(PROVIDERS=providers)):
        link_identity(kim, "partner", "p-kim", "https://other.example.test")
        client = Client()
        password_login(client)
        legacy(client)
        only_app_logout(client.post(LOGOUT))  # 둘이면 하나로 정할 수 없다

    providers["partner"] = {**providers["partner"], "post_logout_redirect_uri": ""}  # 하나는 끈다
    with override_settings(**auth(PROVIDERS=providers)):
        client = Client()
        password_login(client)
        legacy(client)
        assert query_of(ended(client.post(LOGOUT)))["client_id"] == [CLIENT_ID]


def test_legacy_session_of_user_without_enabled_link_is_plain(
    idp: FakeOidcIssuer,
) -> None:
    User.objects.create_user("park", "park@example.test", PASSWORD)
    client = Client()
    password_login(client, "park")
    legacy(client)
    only_app_logout(client.post(LOGOUT))


def test_social_mark_without_token_still_names_the_provider(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    oidc_login(client, idp)
    stored = client.session
    del stored[session.ID_TOKEN]  # 로그인한 뒤에 설정이 켜진 경우
    stored.save()
    assert "id_token_hint" not in query_of(ended(client.post(LOGOUT)))


# ── 끝나는 순서·실패 ───────────────────────────────────────────────────────────


def test_session_is_cleared_before_discovery_and_survives_its_failure(
    kim: User, idp: FakeOidcIssuer
) -> None:
    client = Client()
    oidc_login(client, idp)
    old_key = client.session.session_key
    seen: list[bool] = []

    def boom(issuer: str) -> object:
        seen.append(Session.objects.filter(pk=old_key).exists())
        raise RuntimeError("discovery exploded")

    with patch.object(end_session, "discover", boom):
        only_app_logout(client.post(LOGOUT))
    assert seen == [False]  # 발견에 들어갈 때 앱 세션은 이미 없다
    assert not signed_in(client)


def test_logout_without_a_login_is_plain(idp: FakeOidcIssuer) -> None:
    only_app_logout(Client().post(LOGOUT))


def test_logout_returns_to_204_when_provider_removed_from_settings(
    kim: User, idp: FakeOidcIssuer
) -> None:
    client = Client()
    oidc_login(client, idp)
    with override_settings(**auth(PROVIDERS={})):
        only_app_logout(client.post(LOGOUT))


# ── 비밀 ───────────────────────────────────────────────────────────────────────


def test_token_and_url_never_reach_logs_audit_or_errors(
    kim: User, idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = Client()
    login = oidc_login(client, idp)
    token = token_of(client)
    assert token
    url = ended(client.post(LOGOUT))
    broken = Client()
    oidc_login(broken, idp)
    with patch.object(end_session, "discover", side_effect=RuntimeError("x")):
        broken.post(LOGOUT)
    assert token not in login.content.decode()
    assert token not in caplog.text and url not in caplog.text
    assert "id_token_hint" not in caplog.text
    audit = str(list(AuditEvent.objects.values("action", "meta", "changes", "target_id")))
    assert token not in audit and "id_token_hint" not in audit and END not in audit


def test_callback_repr_hides_the_token() -> None:
    secret = "eyJ.header.secret-signature"
    callback = social.Callback(social.SocialProfile("company", "u"), "login", "", id_token=secret)
    assert secret not in repr(callback) and "secret-signature" not in repr(callback)


# ── 점검 ───────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        123,
        ["https://app.example.test/"],
        "/signed-out/",
        "app.example.test/x",
        "http://app.example.test/x",
        "https://",
    ],
    ids=["int", "list", "relative", "no-scheme", "http", "no-host"],
)
def test_check_rejects_bad_post_logout_redirect_uri(value: object) -> None:
    config = {"type": "oidc", "issuer": ISSUER, "post_logout_redirect_uri": value}
    with override_settings(**auth(PROVIDERS={"company": config})):
        found = checks.check_oidc_providers()
    assert [m.id for m in found] == ["kit_auth.E010"]
    assert "post_logout_redirect_uri" in found[0].msg


def test_check_accepts_unset_https_and_allowed_dev_http() -> None:
    for value in (None, "", BACK):
        config = {"type": "oidc", "issuer": ISSUER, "post_logout_redirect_uri": value}
        with override_settings(**auth(PROVIDERS={"company": config})):
            assert checks.check_oidc_providers() == []
    dev = {"type": "oidc", "issuer": ISSUER, "post_logout_redirect_uri": "http://localhost:8000/"}
    settings = {
        "AUTH": {"PROVIDERS": {"company": dev}},
        "OUTBOUND": {"ALLOW": ["http://localhost:8000"]},
    }
    with override_settings(SANDCORP_KIT=settings):
        assert checks.check_oidc_providers() == []


def test_check_blocks_cookie_only_session_engine_when_enabled() -> None:
    cookie_engine = "django.contrib.sessions.backends.signed_cookies"
    base = {"type": "oidc", "issuer": ISSUER, "client_id": CLIENT_ID}
    on = base | {"post_logout_redirect_uri": BACK}
    off = base
    with override_settings(SESSION_ENGINE=cookie_engine, **auth(PROVIDERS={"company": on})):
        found = checks.check_end_session_engine()
        assert [(m.id, isinstance(m, Error)) for m in found] == [("kit_auth.E015", True)]
    with override_settings(SESSION_ENGINE=cookie_engine, **auth(PROVIDERS={"company": off})):
        assert checks.check_end_session_engine() == []  # 켜지 않은 앱은 전과 같다
    with override_settings(**auth(PROVIDERS={"company": on})):
        assert checks.check_end_session_engine() == []  # 서버에 두는 엔진


def session_pending_ttl() -> int:
    from sandcorp_kit.auth.conf import auth_settings

    return auth_settings().totp_pending_ttl
