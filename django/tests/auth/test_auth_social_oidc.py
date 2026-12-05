"""`kit_auth` 설정 OIDC 제공자(`type: "oidc"`) — 시작·발견 문서·콜백 검증·허용 훅·`next`."""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import User
from django.core.checks import Error
from django.test import Client, override_settings
from django.urls import resolve

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import checks, discovery
from sandcorp_kit.auth.discovery import clear_discovery_cache
from sandcorp_kit.auth.http import social_router
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from tests.oidc_hooks import seen

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db
ISSUER = "https://idp.example.test"
CLIENT_ID = "demo-company"
CALLBACK_ERROR = "social_login_failed"


def auth(**extra: object) -> dict[str, object]:
    return {"SANDCORP_KIT": {"AUTH": extra}}


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def idp(clock: FixedClock) -> Iterator[FakeOidcIssuer]:
    issuer = FakeOidcIssuer(ISSUER, CLIENT_ID, "demo-secret")
    clear_jwks_caches()
    clear_discovery_cache()
    seen.clear()
    with (
        use_network(issuer.network),
        override_settings(**auth(PROVIDERS={"company": issuer.config()})),
    ):
        yield issuer
    clear_jwks_caches()
    clear_discovery_cache()


@pytest.fixture
def kim() -> User:
    user = User.objects.create_user("kim", "kim@example.test", "correct-horse-battery")
    ExternalIdentity.objects.create(
        user=user,
        provider="company",
        provider_sub="u-kim",
        issuer=ISSUER,
        linked_at=now(),
    )
    return user


def begin(client: Client, next_url: str = "") -> str:
    response = client.get("/kit/auth/social/company/start/", {"next": next_url} if next_url else {})
    assert response.status_code == 302, response.content
    return str(response["Location"])


def finish(client: Client, query: dict[str, str]) -> "Response":
    return client.get("/kit/auth/social/company/callback/", query)


def login(
    client: Client, idp: FakeOidcIssuer, sub: str = "u-kim", next_url: str = ""
) -> "Response":
    return finish(client, idp.authorize(begin(client, next_url), sub=sub))


def signed_in(client: Client) -> bool:
    return client.get("/kit/auth/session/").status_code == 200


def refused(response: "Response", reason: str) -> None:
    assert response.status_code == 400
    assert response.json()["error"] == CALLBACK_ERROR
    assert AuditEvent.objects.filter(kind="security", meta__reason=f"social_{reason}").exists()


# ── 시작·로그인 ────────────────────────────────────────────────────────────────


def test_start_builds_authorize_url_and_login_creates_session(
    kim: User, idp: FakeOidcIssuer
) -> None:
    client = Client()
    url = begin(client)
    parts = urlsplit(url)
    query = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == idp.authorize_url
    assert (query["response_type"], query["scope"], query["code_challenge_method"]) == (
        "code",
        "openid",
        "S256",
    )
    assert query["state"] and query["nonce"] and query["code_challenge"]
    response = finish(client, idp.authorize(url, sub="u-kim"))
    assert response.json() == {"status": "ok", "provider": "company"}
    assert signed_in(client)
    assert AuditEvent.objects.filter(
        action="auth.login.succeeded", meta__method="social:company"
    ).exists()


def test_next_relative_redirects_and_external_is_dropped(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    response = login(client, idp, next_url="/dashboard/")
    assert (response.status_code, response["Location"]) == (302, "/dashboard/")
    for evil in ("https://evil.example.test/x", "//evil.example.test/x"):
        other = Client()
        response = login(other, idp, next_url=evil)
        assert response.status_code == 200
        assert "Location" not in response


def test_unconfigured_name_is_unknown_and_presets_stay(idp: FakeOidcIssuer) -> None:
    client = Client()
    assert client.get("/kit/auth/social/nope/start/").status_code == 404
    # 설정에 없는 프리셋도 그대로 404(기존 동작).
    assert client.get("/kit/auth/social/google/start/").status_code == 404


# ── 발견 문서 ──────────────────────────────────────────────────────────────────


def test_discovery_reads_endpoints_and_is_cached(kim: User, idp: FakeOidcIssuer) -> None:
    with override_settings(**auth(PROVIDERS={"company": idp.config(discover=True)})):
        assert signed_in_after(login(Client(), idp))
        login(Client(), idp)
    fetched = [c for c in idp.calls if c.target.endswith("/.well-known/openid-configuration")]
    assert len(fetched) == 1  # 시작·콜백·두 번째 로그인이 한 번의 발견을 나눠 쓴다


def signed_in_after(response: "Response") -> bool:
    return response.status_code == 200


def test_explicit_urls_skip_discovery(kim: User, idp: FakeOidcIssuer) -> None:
    login(Client(), idp)
    assert not [c for c in idp.calls if "openid-configuration" in c.target]


def test_discovery_down_closes_login(idp: FakeOidcIssuer) -> None:
    with override_settings(**auth(PROVIDERS={"company": idp.config(discover=True)})):
        idp.tamper["network_down"] = True
        response = Client().get("/kit/auth/social/company/start/")
    refused(response, "discovery")


def test_discovery_issuer_mismatch_closes_login(idp: FakeOidcIssuer) -> None:
    with override_settings(**auth(PROVIDERS={"company": idp.config(discover=True)})):
        idp.tamper["discovery"] = {"issuer": "https://other.example.test"}
        refused(Client().get("/kit/auth/social/company/start/"), "discovery")


def test_discovery_issuer_trailing_slash_is_not_normalized(idp: FakeOidcIssuer) -> None:
    with override_settings(**auth(PROVIDERS={"company": idp.config(discover=True)})):
        idp.tamper["discovery"] = {"issuer": ISSUER + "/"}
        refused(Client().get("/kit/auth/social/company/start/"), "discovery")


def test_discovery_missing_endpoint_closes_login(idp: FakeOidcIssuer) -> None:
    with override_settings(**auth(PROVIDERS={"company": idp.config(discover=True)})):
        idp.tamper["discovery"] = {"token_endpoint": None}
        refused(Client().get("/kit/auth/social/company/start/"), "discovery")


# ── 콜백 검증 ──────────────────────────────────────────────────────────────────


def test_state_mismatch(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    query = idp.authorize(begin(client), sub="u-kim") | {"state": "forged"}
    refused(finish(client, query), "state")
    assert not signed_in(client)


def test_callback_without_start_is_refused(kim: User, idp: FakeOidcIssuer) -> None:
    refused(finish(Client(), {"code": "x", "state": "y"}), "state")


def test_nonce_mismatch(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    idp.tamper["id_token"] = {"nonce": "someone-elses"}
    refused(login(client, idp), "token")
    assert not signed_in(client)


def test_nonce_missing(kim: User, idp: FakeOidcIssuer) -> None:
    idp.tamper["id_token"] = {"nonce": None}
    refused(login(Client(), idp), "token")


def test_callback_cannot_be_replayed(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    query = idp.authorize(begin(client), sub="u-kim")
    assert finish(client, query).status_code == 200
    # 같은 콜백(같은 state·code·nonce)을 다시 — 시도는 한 번에 사라졌다.
    refused(finish(Client(), query), "state")
    refused(finish(client, query), "state")


def test_pkce_verifier_mismatch(kim: User, idp: FakeOidcIssuer) -> None:
    client = Client()
    query = idp.authorize(begin(client), sub="u-kim")
    session = client.session
    session["kit_auth.social"] = {**session["kit_auth.social"], "verifier": "not-the-verifier"}
    session.save()
    refused(finish(client, query), "exchange")
    assert not signed_in(client)


@pytest.mark.parametrize("flaw", ["bad_signature", "none", "HS256", "EdDSA"])
def test_signature_and_algorithm_flaws(kim: User, idp: FakeOidcIssuer, flaw: str) -> None:
    client = Client()
    if flaw == "bad_signature":
        idp.tamper["bad_signature"] = True
    else:
        idp.tamper["id_token_alg"] = flaw
    refused(login(client, idp), "token")
    assert not signed_in(client)


def test_unsupported_configured_alg_is_a_config_error(idp: FakeOidcIssuer) -> None:
    with override_settings(**auth(PROVIDERS={"company": idp.config(id_token_alg="HS256")})):
        refused(Client().get("/kit/auth/social/company/start/"), "config")


@pytest.mark.parametrize("iss", ["https://other.example.test", ISSUER + "/", ISSUER.upper()])
def test_token_issuer_mismatch(kim: User, idp: FakeOidcIssuer, iss: str) -> None:
    idp.tamper["id_token"] = {"iss": iss}
    refused(login(Client(), idp), "token")


def test_audience_mismatch(kim: User, idp: FakeOidcIssuer) -> None:
    idp.tamper["id_token"] = {"aud": "someone-elses-client"}
    refused(login(Client(), idp), "token")


def test_expired_token(kim: User, idp: FakeOidcIssuer) -> None:
    idp.tamper["id_token_exp_offset"] = -3600
    refused(login(Client(), idp), "token")


def test_expiry_leeway_is_the_kit_value(kim: User, idp: FakeOidcIssuer) -> None:
    idp.tamper["id_token_exp_offset"] = -10  # 30초 여유 안
    assert login(Client(), idp).status_code == 200


# ── 허용 훅·자동 병합 없음 ─────────────────────────────────────────────────────


def with_hook(idp: FakeOidcIssuer, path: str, **extra: object) -> override_settings:
    return override_settings(
        **auth(
            PROVIDERS={"company": idp.config()},
            ALLOW_SOCIAL_LOGIN=f"tests.oidc_hooks.{path}",
            **extra,
        )
    )


def test_hook_allows_by_issuer_and_sub(kim: User, idp: FakeOidcIssuer) -> None:
    with with_hook(idp, "allow_kim"):
        client = Client()
        assert login(client, idp).status_code == 200
        assert signed_in(client)
    assert [(p.provider, p.issuer, p.sub) for p in seen] == [("company", ISSUER, "u-kim")]


def test_hook_denial_makes_no_session_and_audits_without_secrets(
    kim: User, idp: FakeOidcIssuer
) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="company", provider_sub="u-lee", linked_at=now()
    )  # 연결돼 있어도 훅이 먼저다
    with with_hook(idp, "allow_kim"):
        client = Client()
        response = login(client, idp, sub="u-lee")
    assert response.status_code == 401
    assert not signed_in(client)
    event = AuditEvent.objects.get(kind="security", meta__reason="not_allowed")
    assert event.meta["provider"] == "company"
    assert event.meta["issuer"] == ISSUER
    assert event.meta["sub"] == "u-lee"
    assert not AuditEvent.objects.filter(action="auth.login.succeeded").exists()
    dump = str(list(AuditEvent.objects.values_list("meta", flat=True)))
    assert "id_token" not in dump and "code" not in dump.replace("provider", "")


@pytest.mark.parametrize("path", ["allow_broken", "allow_truthy"])
def test_hook_error_or_non_true_denies(kim: User, idp: FakeOidcIssuer, path: str) -> None:
    with with_hook(idp, path):
        client = Client()
        assert login(client, idp).status_code == 401
        assert not signed_in(client)


def test_same_email_is_never_auto_linked(idp: FakeOidcIssuer) -> None:
    User.objects.create_user("kim", "kim@example.test", "correct-horse-battery")
    client = Client()
    response = finish(client, idp.authorize(begin(client), sub="u-new", email="kim@example.test"))
    assert response.status_code == 401
    assert AuditEvent.objects.filter(kind="security", meta__reason="same_email").exists()
    assert not ExternalIdentity.objects.exists()
    assert not signed_in(client)


def test_first_login_policy_still_applies(idp: FakeOidcIssuer) -> None:
    with override_settings(
        **auth(
            PROVIDERS={"company": idp.config()},
            ON_FIRST_SOCIAL_LOGIN="tests.auth.test_auth_social.make_user",
        )
    ):
        client = Client()
        response = finish(
            client,
            idp.authorize(begin(client), sub="u-9", email="new@example.test"),
        )
    assert response.status_code == 401  # 이메일 미확인 → 정책이 거부


# ── 설정 없음·시스템 점검 ──────────────────────────────────────────────────────


def test_hook_unset_keeps_existing_behavior(kim: User, idp: FakeOidcIssuer) -> None:
    assert login(Client(), idp).status_code == 200


@pytest.mark.parametrize(
    "config",
    [
        {"type": "saml"},
        {"type": "oidc", "issuer": "http://idp.example.test"},
        {"type": "oidc", "issuer": ISSUER, "id_token_alg": "none"},
        {"type": "oidc", "issuer": ISSUER, "scope": "email"},
        {"type": "oidc"},
    ],
)
def test_check_rejects_bad_oidc_provider(config: dict[str, object]) -> None:
    with override_settings(**auth(PROVIDERS={"company": config})):
        assert [m.id for m in checks.check_oidc_providers()] == ["kit_auth.E010"]


def test_check_accepts_good_oidc_provider_and_presets() -> None:
    good = {"type": "oidc", "issuer": ISSUER, "id_token_alg": "EdDSA", "scope": "openid email"}
    providers = {"company": good, "google": {"client_id": "a", "client_secret": "b"}}
    with override_settings(**auth(PROVIDERS=providers)):
        assert checks.check_oidc_providers() == []
    with override_settings(**auth(PROVIDERS={"google": {"type": "oidc", "issuer": ISSUER}})):
        assert [m.id for m in checks.check_oidc_providers()] == ["kit_auth.E010"]


def test_check_allow_hook_path() -> None:
    with override_settings(**auth(ALLOW_SOCIAL_LOGIN="tests.nope.missing")):
        found = checks.check_allow_social_login()
        assert [(m.id, isinstance(m, Error)) for m in found] == [("kit_auth.E009", True)]
    with override_settings(**auth(ALLOW_SOCIAL_LOGIN="tests.oidc_hooks.allow_kim")):
        assert checks.check_allow_social_login() == []


# ── 리뷰 고침 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["raw", "hash", "omit"])
def test_hook_denial_audit_follows_login_id_in_audit(
    kim: User, idp: FakeOidcIssuer, mode: str
) -> None:
    with with_hook(idp, "allow_kim", LOGIN_ID_IN_AUDIT=mode):
        login(Client(), idp, sub="u-lee")
    meta = AuditEvent.objects.get(kind="security", meta__reason="not_allowed").meta
    assert meta["issuer"] == ISSUER
    if mode == "raw":
        assert meta["sub"] == "u-lee"
    else:
        assert "sub" not in meta and "u-lee" not in str(meta)
        assert ("sub_hash" in meta) == (mode == "hash")


def other_issuer(clock: FixedClock) -> FakeOidcIssuer:
    return FakeOidcIssuer("https://idp2.example.test", CLIENT_ID, "demo-secret")


def test_changed_issuer_does_not_inherit_the_old_identity(
    kim: User, idp: FakeOidcIssuer, clock: FixedClock
) -> None:
    new = other_issuer(clock)
    with (
        use_network(new.network),
        override_settings(**auth(PROVIDERS={"company": new.config()})),
    ):
        client = Client()
        response = login(client, new, sub="u-kim")  # 같은 이름·같은 sub, 다른 발급자
    assert response.status_code == 401
    assert not signed_in(client)
    assert AuditEvent.objects.filter(kind="security", meta__reason="issuer_changed").exists()
    identity = ExternalIdentity.objects.get()
    assert (identity.user_id, identity.issuer) == (kim.pk, ISSUER)  # 다시 묶지 않는다


def test_identity_without_issuer_under_oidc_provider_is_refused(idp: FakeOidcIssuer) -> None:
    user = User.objects.create_user("old", "old@example.test", "correct-horse-battery")
    ExternalIdentity.objects.create(
        user=user, provider="company", provider_sub="u-old", linked_at=now()
    )
    client = Client()
    assert login(client, idp, sub="u-old").status_code == 401
    assert AuditEvent.objects.filter(kind="security", meta__reason="issuer_changed").exists()
    assert not signed_in(client)


def test_new_identity_records_issuer(idp: FakeOidcIssuer) -> None:
    with with_hook(idp, "allow_all", ON_FIRST_SOCIAL_LOGIN="tests.oidc_hooks.first_login"):
        assert login(Client(), idp, sub="u-new").status_code == 200
    identity = ExternalIdentity.objects.get()
    assert (identity.provider, identity.provider_sub, identity.issuer) == (
        "company",
        "u-new",
        ISSUER,
    )


def test_link_records_issuer_and_refuses_other_issuer_row(
    kim: User, idp: FakeOidcIssuer, clock: FixedClock
) -> None:
    other = User.objects.create_user("lee", "lee@example.test", "correct-horse-battery")
    client = Client()
    client.post(
        "/kit/auth/login/",
        {"username": "lee", "password": "correct-horse-battery"},
        "application/json",
    )
    url = client.get("/kit/auth/social/company/start/", {"intent": "link"})["Location"]
    assert finish(client, idp.authorize(url, sub="u-lee")).json()["status"] == "linked"
    assert ExternalIdentity.objects.get(user=other).issuer == ISSUER
    # 다른 발급자의 같은 sub 로 이어 보면 남의 행으로 본다.
    new = other_issuer(clock)
    with (
        use_network(new.network),
        override_settings(**auth(PROVIDERS={"company": new.config()})),
    ):
        url = client.get("/kit/auth/social/company/start/", {"intent": "link"})["Location"]
        refused_link = finish(client, new.authorize(url, sub="u-lee"))
    assert refused_link.status_code == 409
    assert ExternalIdentity.objects.filter(user=other).count() == 1


def test_discovery_requires_https_endpoints(idp: FakeOidcIssuer) -> None:
    http = "http://idp.example.test/oauth/token"
    with override_settings(**auth(PROVIDERS={"company": idp.config(discover=True)})):
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            clear_discovery_cache()
            idp.tamper["discovery"] = {key: http}
            refused(Client().get("/kit/auth/social/company/start/"), "discovery")


def test_discovery_http_endpoint_only_for_allowed_origin(idp: FakeOidcIssuer) -> None:
    http = "http://idp.example.test/oauth/token"
    settings = auth(PROVIDERS={"company": idp.config(discover=True)})
    settings["SANDCORP_KIT"]["OUTBOUND"] = {"ALLOW": ["http://idp.example.test"]}  # type: ignore[index]
    with override_settings(**settings):
        idp.tamper["discovery"] = {"token_endpoint": http}
        assert Client().get("/kit/auth/social/company/start/").status_code == 302


def test_discovery_fetch_does_not_hold_the_lock(
    idp: FakeOidcIssuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[bool] = []
    real = discovery._fetch

    def spy(issuer: str) -> discovery.Discovery:
        held.append(discovery._lock.locked())
        return real(issuer)

    monkeypatch.setattr(discovery, "_fetch", spy)
    discovery.discover(ISSUER)
    assert held == [False]


def test_hook_exception_is_logged_by_class_only(
    kim: User, idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.WARNING, logger="sandcorp_kit.auth"),
        with_hook(idp, "allow_broken"),
    ):
        assert login(Client(), idp).status_code == 401
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "ALLOW_SOCIAL_LOGIN" in messages and "RuntimeError" in messages
    assert "앱 훅이 터졌다" not in messages and "u-kim" not in messages
    assert all(r.exc_info is None for r in caplog.records)


# ── link 도 허용 훅을 부른다 · 소셜 길만 붙이기 ────────────────────────────────


def signed_in_as_lee(client: Client) -> User:
    lee = User.objects.create_user("lee", "lee@example.test", "correct-horse-battery")
    client.post(
        "/kit/auth/login/",
        {"username": "lee", "password": "correct-horse-battery"},
        "application/json",
    )
    return lee


def link(client: Client, idp: FakeOidcIssuer, sub: str) -> "Response":
    url = client.get("/kit/auth/social/company/start/", {"intent": "link"})["Location"]
    return finish(client, idp.authorize(url, sub=sub))


def test_link_with_denied_sub_makes_no_identity_and_audits(idp: FakeOidcIssuer) -> None:
    with with_hook(idp, "allow_kim"):
        client = Client()
        signed_in_as_lee(client)
        response = link(client, idp, "u-lee")
    assert response.status_code == 401
    assert response.json()["error"] == "identity_not_linked"
    assert not ExternalIdentity.objects.exists()
    event = AuditEvent.objects.get(kind="security", action="auth.identity.link_refused")
    assert event.meta["reason"] == "not_allowed"
    assert (event.meta["provider"], event.meta["issuer"], event.meta["sub"]) == (
        "company",
        ISSUER,
        "u-lee",
    )
    assert not AuditEvent.objects.filter(action="auth.identity.linked").exists()
    assert [p.sub for p in seen] == ["u-lee"]


@pytest.mark.parametrize("path", ["allow_broken", "allow_truthy"])
def test_link_hook_error_or_non_true_denies(idp: FakeOidcIssuer, path: str) -> None:
    with with_hook(idp, path):
        client = Client()
        signed_in_as_lee(client)
        assert link(client, idp, "u-lee").status_code == 401
    assert not ExternalIdentity.objects.exists()


def test_link_with_allowed_sub_links(idp: FakeOidcIssuer) -> None:
    with with_hook(idp, "allow_kim"):
        client = Client()
        lee = signed_in_as_lee(client)
        assert link(client, idp, "u-kim").json()["status"] == "linked"
    assert ExternalIdentity.objects.get(user=lee).provider_sub == "u-kim"


def test_link_without_hook_is_unchanged(idp: FakeOidcIssuer) -> None:
    client = Client()
    lee = signed_in_as_lee(client)
    assert link(client, idp, "u-lee").json()["status"] == "linked"
    assert ExternalIdentity.objects.get(user=lee).provider_sub == "u-lee"
    assert not AuditEvent.objects.filter(action="auth.identity.link_refused").exists()


SOCIAL_ONLY = override_settings(ROOT_URLCONF="tests.social_only_urls")


def test_social_router_without_link_has_only_the_two_login_routes() -> None:
    def names(*, link: bool) -> list[str]:
        router = social_router(link=link)
        return [o.url_name for view in router.path_operations.values() for o in view.operations]

    login_only = ["kit-auth-social-start", "kit-auth-social-callback"]
    assert names(link=False) == login_only
    assert names(link=True) == [
        *login_only,
        "kit-auth-social-identities",
        "kit-auth-social-unlink",
    ]


@pytest.mark.parametrize("mount", ["only", "nolink"])
def test_callback_address_is_under_the_mount_of_the_start_request(
    idp: FakeOidcIssuer, mount: str
) -> None:
    with SOCIAL_ONLY:
        url = Client().get(f"/{mount}/social/company/start/")["Location"]
        redirect = parse_qs(urlsplit(url).query)["redirect_uri"][0]
        assert urlsplit(redirect).path == f"/{mount}/social/company/callback/"
        assert resolve(urlsplit(redirect).path).url_name == "kit-auth-social-callback"
        assert resolve(urlsplit(redirect).path).namespace == f"kt-social-{mount}"


def test_configured_redirect_uri_wins_over_the_mounted_path(idp: FakeOidcIssuer) -> None:
    fixed = "https://app.example.test/login/company"
    config = idp.config() | {"redirect_uri": fixed}
    with override_settings(**auth(PROVIDERS={"company": config})), SOCIAL_ONLY:
        url = Client().get("/only/social/company/start/")["Location"]
    assert parse_qs(urlsplit(url).query)["redirect_uri"] == [fixed]


def test_social_only_urlconf_has_no_password_entry(idp: FakeOidcIssuer) -> None:
    with SOCIAL_ONLY:
        client = Client()
        assert client.post("/only/login/", {}, "application/json").status_code == 404
        assert client.get("/only/session/").status_code == 404
        assert client.get("/only/social/company/start/").status_code == 302


def test_social_only_login_works(kim: User, idp: FakeOidcIssuer) -> None:
    with SOCIAL_ONLY:
        client = Client()
        url = client.get("/only/social/company/start/")["Location"]
        response = client.get("/only/social/company/callback/", idp.authorize(url, sub="u-kim"))
        assert response.status_code == 200 and response.json()["status"] == "ok"


def test_link_off_refuses_link_start_without_identity(idp: FakeOidcIssuer) -> None:
    client = Client()
    signed_in_as_lee(client)
    with SOCIAL_ONLY:
        response = client.get("/nolink/social/company/start/", {"intent": "link"})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_args"
    event = AuditEvent.objects.get(kind="security", action="auth.identity.link_refused")
    assert event.meta["reason"] == "link_disabled"
    assert not ExternalIdentity.objects.exists()


def test_link_off_keeps_login_and_default_keeps_link(idp: FakeOidcIssuer) -> None:
    client = Client()
    signed_in_as_lee(client)
    with SOCIAL_ONLY:
        assert client.get("/nolink/social/company/start/").status_code == 302
        assert client.get("/only/social/company/start/", {"intent": "link"}).status_code == 302
        assert client.get("/nolink/social/company/start/", {"intent": "bogus"}).status_code == 400


def test_link_off_callback_refuses_a_link_attempt_started_elsewhere(idp: FakeOidcIssuer) -> None:
    client = Client()
    signed_in_as_lee(client)
    with SOCIAL_ONLY:
        url = client.get("/only/social/company/start/", {"intent": "link"})["Location"]
        response = client.get("/nolink/social/company/callback/", idp.authorize(url, sub="u-lee"))
    assert response.status_code == 400
    assert not ExternalIdentity.objects.exists()


# ── ID 토큰 알고리즘 고르기(#205)·가짜 발급자의 EdDSA(#206) ──────────────────────

ADVERTISED = "id_token_signing_alg_values_supported"


@pytest.fixture
def eddsa(clock: FixedClock) -> Iterator[FakeOidcIssuer]:
    issuer = FakeOidcIssuer(ISSUER, CLIENT_ID, "demo-secret", id_token_alg="EdDSA")
    clear_jwks_caches()
    clear_discovery_cache()
    with use_network(issuer.network), discovered(issuer):
        yield issuer
    clear_jwks_caches()
    clear_discovery_cache()


def discovered(idp: FakeOidcIssuer, **extra: object) -> override_settings:
    """끝점을 발견 문서에서 읽는 설정."""
    return override_settings(**auth(PROVIDERS={"company": idp.config(discover=True, **extra)}))


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "sandcorp_kit.auth.social" and r.levelno == logging.WARNING
    ]


def test_unset_alg_follows_eddsa_only_issuer(
    kim: User, eddsa: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    client = Client()
    assert login(client, eddsa).status_code == 200
    assert signed_in(client)
    assert warnings_of(caplog) == []


@pytest.mark.parametrize("flaw", ["bad_signature", "none", "HS256", "EdDSA"])
def test_eddsa_issuer_still_rejects_flawed_tokens(
    kim: User, eddsa: FakeOidcIssuer, flaw: str
) -> None:
    if flaw == "bad_signature":
        eddsa.tamper["bad_signature"] = True
    else:
        eddsa.tamper["id_token_alg"] = flaw  # `EdDSA` 는 JWKS 에 없는 일회용 키
    refused(login(Client(), eddsa), "token")


@pytest.mark.parametrize("advertised", [["EdDSA", "RS256"], ["RS256", "EdDSA"]])
def test_unset_alg_prefers_rs256_whatever_the_advertised_order(
    kim: User, idp: FakeOidcIssuer, advertised: list[str]
) -> None:
    idp.tamper["discovery"] = {ADVERTISED: advertised}
    with discovered(idp):
        assert login(Client(), idp).status_code == 200


@pytest.mark.parametrize("advertised", [["ES256", "HS256", "none"], [], "RS256"])
def test_no_common_alg_is_refused_with_a_reason(
    idp: FakeOidcIssuer, advertised: object, caplog: pytest.LogCaptureFixture
) -> None:
    idp.tamper["discovery"] = {ADVERTISED: advertised}
    with discovered(idp):
        refused(Client().get("/kit/auth/social/company/start/"), "discovery")
    event = AuditEvent.objects.get(kind="security", meta__reason="social_discovery")
    assert event.meta["detail"] == "no_common_id_token_alg"
    [message] = warnings_of(caplog)
    assert "company" in message and ADVERTISED in message


def test_missing_advertised_field_falls_back_to_rs256_with_a_warning(
    kim: User, idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    idp.tamper["discovery"] = {ADVERTISED: None}
    with discovered(idp):
        assert login(Client(), idp).status_code == 200
    assert any(ADVERTISED in m and "RS256" in m for m in warnings_of(caplog))


def test_configured_alg_wins_over_discovery_and_warns(
    kim: User, idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    idp.tamper["discovery"] = {ADVERTISED: ["EdDSA"]}
    with discovered(idp, id_token_alg="RS256"):
        assert login(Client(), idp).status_code == 200  # 설정값 RS256 만 쓴다
    assert any("RS256" in m and "EdDSA" in m for m in warnings_of(caplog))


def test_configured_alg_mismatch_does_not_switch_to_the_advertised_one(
    kim: User, eddsa: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    with discovered(eddsa, id_token_alg="RS256"):
        refused(login(Client(), eddsa), "token")
    assert warnings_of(caplog)


def test_configured_alg_matching_discovery_is_quiet(
    kim: User, eddsa: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    with discovered(eddsa, id_token_alg="EdDSA"):
        assert login(Client(), eddsa).status_code == 200
    assert warnings_of(caplog) == []


def test_all_endpoints_given_reads_no_discovery_and_keeps_rs256(
    kim: User, idp: FakeOidcIssuer
) -> None:
    assert login(Client(), idp).status_code == 200
    assert not [c for c in idp.calls if "openid-configuration" in str(c)]


def test_fake_issuer_rejects_an_unknown_signing_alg() -> None:
    with pytest.raises(ValueError, match="id_token_alg"):
        FakeOidcIssuer(ISSUER, CLIENT_ID, "demo-secret", id_token_alg="HS256")


# ── alg 어긋남 진단·「비움」·경고 한 번(#211) ─────────────────────────────────


def test_alg_mismatch_is_named_in_audit_and_log(
    kim: User, eddsa: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    urls = {  # 끝점 셋을 다 줘 발견 문서를 받지 않으면 RS256 이다
        "authorize_url": eddsa.authorize_url,
        "token_url": eddsa.token_url,
        "jwks_uri": eddsa.jwks_uri,
    }
    with override_settings(**auth(PROVIDERS={"company": eddsa.config() | urls})):
        refused(login(Client(), eddsa), "token")
    event = AuditEvent.objects.get(kind="security", meta__reason="social_token")
    assert event.meta["detail"] == "alg_mismatch"
    [message] = warnings_of(caplog)
    assert "'EdDSA'" in message and "id_token_alg" in message and "RS256" in message


def test_unsupported_header_alg_is_not_told_to_configure_it(
    kim: User, idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    with patch("jwt.get_unverified_header", return_value={"alg": "HS256", "kid": "k"}):
        refused(login(Client(), idp), "token")
    [message] = warnings_of(caplog)
    assert "지원하지 않는 alg" in message and "id_token_alg" not in message


def test_header_alg_is_cut_in_the_log(
    kim: User, idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    long = "X" * 500
    with patch("jwt.get_unverified_header", return_value={"alg": long, "kid": "k"}):
        refused(login(Client(), idp), "token")
    [message] = warnings_of(caplog)
    assert long not in message and "X" * 20 in message and len(message) < 300


@pytest.mark.parametrize("blank", ["", None])
def test_blank_alg_means_unset_to_check_and_runtime(
    kim: User, eddsa: FakeOidcIssuer, blank: object
) -> None:
    with discovered(eddsa, id_token_alg=blank):
        assert checks.check_oidc_providers() == []
        assert login(Client(), eddsa).status_code == 200


@pytest.mark.parametrize("bad", [0, False, 256, ["RS256"], {"alg": "RS256"}])
def test_non_string_alg_is_a_config_error(idp: FakeOidcIssuer, bad: object) -> None:
    with discovered(idp, id_token_alg=bad):
        assert [m.id for m in checks.check_oidc_providers()] == ["kit_auth.E010"]
        refused(Client().get("/kit/auth/social/company/start/"), "config")


@pytest.mark.parametrize(
    ("advertised", "configured", "status"),
    [(None, {}, 200), (["EdDSA"], {"id_token_alg": "RS256"}, 200)],
    ids=["field-missing", "config-differs"],
)
def test_discovery_warning_is_logged_once_per_document(
    kim: User,
    idp: FakeOidcIssuer,
    caplog: pytest.LogCaptureFixture,
    advertised: list[str] | None,
    configured: dict[str, object],
    status: int,
) -> None:
    idp.tamper["discovery"] = {ADVERTISED: advertised}
    with discovered(idp, **configured):
        assert login(Client(), idp).status_code == status  # 시작·콜백
        assert login(Client(), idp).status_code == status
        assert len(warnings_of(caplog)) == 1
        clear_discovery_cache()  # 문서를 다시 받으면 다시 한 번
        idp.tamper["discovery"] = {ADVERTISED: advertised}
        assert login(Client(), idp).status_code == status
    assert len(warnings_of(caplog)) == 2


def test_no_common_alg_warning_is_once_and_every_refusal_is_audited(
    idp: FakeOidcIssuer, caplog: pytest.LogCaptureFixture
) -> None:
    idp.tamper["discovery"] = {ADVERTISED: ["ES256"]}
    with discovered(idp):
        for _ in range(3):
            refused(Client().get("/kit/auth/social/company/start/"), "discovery")
    assert len(warnings_of(caplog)) == 1
    assert AuditEvent.objects.filter(meta__detail="no_common_id_token_alg").count() == 3
