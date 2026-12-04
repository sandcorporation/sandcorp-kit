"""`kit_auth` 인가 서버 — ID 토큰·리프레시 회전·회수·키 회전·동의·CIMD·메타데이터."""

import base64
import hashlib
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from django.contrib.auth.models import User
from django.db import connection

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd, issuer, keys
from sandcorp_kit.auth.models import Consent, OAuthClient, RefreshTokenFamily
from sandcorp_kit.auth.testing import (
    TEST_ED25519_KID,
    TEST_RSA_KID,
    install_test_keys,
    pkce_pair,
    recorded_cimd,
)
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from tests.oauth import (
    API,
    CALLBACK,
    authorize_params,
    exchange,
    https,
    issue,
    oauth_client,
    post_form,
    redirect_query,
    refresh,
    sign_in,
)
from tests.people import member

pytestmark = pytest.mark.django_db

BOOKINGS = "/api/bookings"
CLAUDE = Path(__file__).resolve().parents[3] / "spec/vectors/auth/cimd/claude-ai.json"
CLAUDE_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def hanbit(clock: FixedClock) -> Tenant:
    install_test_keys()
    return Tenant.objects.create(slug="hanbit", name="한빛 수학학원")


@pytest.fixture
def owner(hanbit: Tenant) -> Membership:
    return member(hanbit, "owner", "owner")


@pytest.fixture
def app(hanbit: Tenant) -> OAuthClient:
    return oauth_client()


def _api(token: str) -> int:
    return (
        https(Authorization=f"Bearer {token}", **{"X-Tenant": "hanbit"}).get(BOOKINGS).status_code
    )


def _header(token: str) -> dict[str, object]:
    return jwt.get_unverified_header(token)


def _rejected(reason: str) -> bool:
    return AuditEvent.objects.filter(action="auth.token.rejected", meta__reason=reason).exists()


# ── 발급과 ID 토큰 ────────────────────────────────────────────────────────


def test_access_token_claims_and_api(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    assert tokens["token_type"].lower() == "bearer"
    assert "id_token" not in tokens  # openid 를 청하지 않았다
    assert _header(tokens["access_token"]) == {
        "alg": "EdDSA",
        "kid": TEST_ED25519_KID,
        "typ": "at+jwt",
    }
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    assert claims["aud"] == API
    assert claims["sub"] == str(owner.user_id)
    assert claims["tenant"] == "hanbit"
    assert claims["client_id"] == "academy-app"
    assert claims["scope"] == "booking.read"
    assert claims["gv"] == 1
    assert claims["exp"] - claims["iat"] == issuer.ACCESS_TTL
    assert _api(tokens["access_token"]) == 200


def test_id_token_rs256_with_nonce_and_at_hash(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id), scope="openid booking.read", nonce="n-1")
    id_token = tokens["id_token"]
    assert _header(id_token) == {"alg": "RS256", "kid": TEST_RSA_KID, "typ": "JWT"}
    public = jwt.PyJWKSet.from_dict(https().get("/oauth/jwks.json").json())[TEST_RSA_KID]
    claims = jwt.decode(
        id_token,
        public.key,
        algorithms=["RS256"],
        audience="academy-app",
        options={"verify_exp": False, "verify_iat": False},  # 시험 시계는 멈춰 있다
    )
    assert claims["exp"] > claims["iat"]
    assert claims["iss"] == "https://api.academy.test"
    assert claims["sub"] == str(owner.user_id)
    assert claims["nonce"] == "n-1"
    assert "auth_time" in claims
    digest = hashlib.sha256(tokens["access_token"].encode()).digest()
    assert claims["at_hash"] == base64.urlsafe_b64encode(digest[:16]).rstrip(b"=").decode()
    # ID 토큰은 액세스 토큰이 아니다(typ·aud 가 다르다)
    assert _api(id_token) == 401
    userinfo = https(Authorization=f"Bearer {tokens['access_token']}").get("/oauth/userinfo")
    assert userinfo.json() == {"sub": str(owner.user_id)}


def test_userinfo_needs_openid(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    response = https(Authorization=f"Bearer {tokens['access_token']}").get("/oauth/userinfo")
    assert response.status_code in {401, 403}


def test_confidential_client_wrong_secret(owner: Membership, hanbit: Tenant) -> None:
    oauth_client("backoffice", secret="right-secret")
    verifier = "c" * 43
    browser = sign_in(owner.user_id)
    params = authorize_params(verifier, client_id="backoffice")
    code = redirect_query(browser.get("/oauth/authorize", params))["code"]
    bad = exchange(https(), code, verifier, client_id="backoffice", client_secret="wrong-secret")
    assert bad.status_code == 401
    assert bad.json()["error"] == "invalid_client"
    good = exchange(https(), code, verifier, client_id="backoffice", client_secret="right-secret")
    assert good.status_code == 200, good.content


def test_public_client_cannot_send_secret(owner: Membership, app: OAuthClient) -> None:
    verifier = "p" * 43
    code = redirect_query(
        sign_in(owner.user_id).get("/oauth/authorize", authorize_params(verifier))
    )
    response = exchange(https(), code["code"], verifier, client_secret="anything")
    assert response.status_code == 401


# ── 리프레시 ──────────────────────────────────────────────────────────────


def test_refresh_rotates_and_reuse_revokes_family(owner: Membership, app: OAuthClient) -> None:
    first = issue(sign_in(owner.user_id))
    rotated = refresh(https(), first["refresh_token"])
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert second["scope"] == "booking.read"
    # 쓴 토큰을 다시 내면 패밀리 전체가 폐기된다
    reuse = refresh(https(), first["refresh_token"])
    assert reuse.status_code == 400
    assert reuse.json()["error"] == "invalid_grant"
    assert refresh(https(), second["refresh_token"]).status_code == 400
    family = RefreshTokenFamily.objects.get()
    assert family.revoke_reason == "reuse"
    assert AuditEvent.objects.filter(action="auth.token.reuse_detected").count() == 1


def test_refresh_resource_must_match(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    response = refresh(https(), tokens["refresh_token"], resource="https://api.academy.test/mcp")
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"


def test_refresh_expires(clock: FixedClock, owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    clock.advance(issuer.REFRESH_TTL + 1)
    assert refresh(https(), tokens["refresh_token"]).status_code == 400


def test_revocation_endpoint(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    form = {"token": tokens["refresh_token"], "client_id": "academy-app"}
    assert post_form(https(), "/oauth/revoke", form).status_code == 200
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    # 모르는 토큰도 200(RFC 7009 §2.2)
    unknown = {"token": "nope", "client_id": "academy-app"}
    assert post_form(https(), "/oauth/revoke", unknown).status_code == 200


# ── 회수(gv) — 같은 초 안에서도 즉시 ────────────────────────────────────


def test_membership_disabled_revokes_now(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    assert _api(tokens["access_token"]) == 200
    owner.status = Membership.Status.DISABLED
    owner.save()
    assert _api(tokens["access_token"]) == 401
    assert refresh(https(), tokens["refresh_token"]).status_code == 400


def test_user_deactivated_revokes(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    user = User.objects.get(pk=owner.user_id)
    user.is_active = False
    user.save()
    assert _api(tokens["access_token"]) == 401


def test_client_disabled_revokes(owner: Membership, app: OAuthClient) -> None:
    tokens = issue(sign_in(owner.user_id))
    app.active = False
    app.save()
    assert _api(tokens["access_token"]) == 401
    assert _rejected("revoked")


def test_reissue_after_revoke_is_valid(owner: Membership, app: OAuthClient) -> None:
    browser = sign_in(owner.user_id)
    old = issue(browser)
    issuer.revoke_grants(reason="test", user_id=owner.user_id)
    new = issue(browser, verifier="w" * 43)
    assert _api(old["access_token"]) == 401
    assert _api(new["access_token"]) == 200


# ── 동의 ──────────────────────────────────────────────────────────────────


def test_consent_screen_deny_allow_and_revoke(owner: Membership, hanbit: Tenant) -> None:
    oauth_client("partner-app", first_party=False)
    browser = sign_in(owner.user_id)
    verifier = "d" * 43
    params = authorize_params(verifier, client_id="partner-app")
    screen = browser.get("/oauth/authorize", params)
    assert screen.status_code == 200
    assert b"booking.read" in screen.content
    query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
    denied = browser.post("/oauth/authorize" + query, {"decision": "deny"})
    assert redirect_query(denied)["error"] == "access_denied"
    allowed = browser.post("/oauth/authorize" + query, {"decision": "allow"})
    code = redirect_query(allowed)["code"]
    consent = Consent.objects.get()
    assert consent.scopes == ["booking.read", "openid"]
    assert AuditEvent.objects.filter(action="auth.consent.granted").exists()
    # 두 번째는 화면 없이 바로
    assert browser.get("/oauth/authorize", params).status_code == 302
    tokens = exchange(https(), code, verifier, client_id="partner-app").json()
    assert _api(tokens["access_token"]) == 200
    listed = browser.get("/oauth/consents").json()["items"]
    assert [item["client_id"] for item in listed] == ["partner-app"]
    assert browser.post(f"/oauth/consents/{consent.pk}/revoke").status_code == 204
    assert _api(tokens["access_token"]) == 401  # 같은 초
    assert refresh(https(), tokens["refresh_token"], client_id="partner-app").status_code == 400
    assert AuditEvent.objects.filter(action="auth.consent.revoked").exists()
    assert browser.get("/oauth/authorize", params).status_code == 200  # 다시 묻는다


def test_authorize_needs_login(app: OAuthClient) -> None:
    response = https().get("/oauth/authorize", authorize_params("v" * 43))
    assert response.status_code == 302
    assert response["Location"].startswith("/kit/auth/login/?next=")


# ── 서명 키 ──────────────────────────────────────────────────────────────


def test_key_rotation_keeps_old_tokens_and_revoke_drops_them(
    owner: Membership, app: OAuthClient
) -> None:
    browser = sign_in(owner.user_id)
    old = issue(browser)
    keys.rotate("EdDSA")
    new = issue(browser, verifier="r" * 43)
    assert _header(new["access_token"])["kid"] != TEST_ED25519_KID
    assert _api(old["access_token"]) == 200
    kids = {key["kid"] for key in https().get("/oauth/jwks.json").json()["keys"]}
    assert TEST_ED25519_KID in kids
    keys.revoke(TEST_ED25519_KID)
    assert _api(old["access_token"]) == 401  # 유예 0
    assert _api(new["access_token"]) == 200
    kids = {key["kid"] for key in https().get("/oauth/jwks.json").json()["keys"]}
    assert TEST_ED25519_KID not in kids
    assert AuditEvent.objects.filter(action="auth.key.revoked").exists()


def test_jwks_has_no_private_parts(hanbit: Tenant) -> None:
    for key in https().get("/oauth/jwks.json").json()["keys"]:
        assert not {"d", "p", "q", "dp", "dq", "qi"} & key.keys()


# ── 메타데이터 ────────────────────────────────────────────────────────────


def test_server_metadata(hanbit: Tenant) -> None:
    for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
        data = https().get(path).json()
        assert data["issuer"] == "https://api.academy.test"
        assert data["code_challenge_methods_supported"] == ["S256"]
        assert data["client_id_metadata_document_supported"] is True
        assert data["jwks_uri"] == "https://api.academy.test/oauth/jwks.json"


# ── CIMD ─────────────────────────────────────────────────────────────────


def test_cimd_client_from_recorded_claude(owner: Membership) -> None:
    verifier = "m" * 43
    _, challenge = pkce_pair(verifier)
    params = {
        "response_type": "code",
        "client_id": CLAUDE_ID,
        "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
        "scope": "booking.read",
        "state": "st-1",
        "resource": API,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    with cimd.use_fetcher(recorded_cimd(CLAUDE)):
        browser = sign_in(owner.user_id)
        screen = browser.get("/oauth/authorize", params)
        assert screen.status_code == 200  # 처음 보는 클라이언트는 동의를 묻는다
        # 이름은 문서가 정한다 — 누구의 문서인지 주소를 함께 보인다(#67-6).
        assert CLAUDE_ID in screen.content.decode()
        client = OAuthClient.objects.get(client_id=CLAUDE_ID)
        assert client.type == OAuthClient.Type.PUBLIC
        assert client.name == "Claude"
        query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
        allowed = browser.post("/oauth/authorize" + query, {"decision": "allow"})
        code = redirect_query(allowed)["code"]
        form = {
            "grant_type": "authorization_code",
            "client_id": CLAUDE_ID,
            "code": code,
            "redirect_uri": params["redirect_uri"],
            "resource": API,
            "code_verifier": verifier,
        }
        response = post_form(https(), "/oauth/token", form)
    assert response.status_code == 200, response.content


def test_cimd_rejected_document_is_recorded(owner: Membership) -> None:
    params = authorize_params("m" * 43, client_id="https://evil.example/meta")
    with cimd.use_fetcher(recorded_cimd(CLAUDE)):  # evil.example 은 해석 실패
        response = sign_in(owner.user_id).get("/oauth/authorize", params)
    assert response.status_code == 400
    assert AuditEvent.objects.filter(action="auth.cimd.rejected", meta__reason="dns").exists()
    assert not OAuthClient.objects.filter(client_id="https://evil.example/meta").exists()


# ── 기록에 토큰이 남지 않는다 ─────────────────────────────────────────────


def test_tokens_and_codes_never_reach_records(owner: Membership, app: OAuthClient) -> None:
    browser = sign_in(owner.user_id)
    tokens = issue(browser)
    refresh(https(), tokens["refresh_token"])
    refresh(https(), tokens["refresh_token"])  # 재사용 → 보안 기록
    dumped = str(list(AuditEvent.objects.values()))
    for value in (tokens["access_token"], tokens["refresh_token"]):
        assert value not in dumped
    from sandcorp_kit.auth.models import AuthorizationCode, RefreshToken

    stored = str(list(RefreshToken.objects.values())) + str(
        list(AuthorizationCode.objects.values())
    )
    assert tokens["refresh_token"] not in stored


def test_callback_constant_is_registered(app: OAuthClient) -> None:
    assert app.redirect_uris == [CALLBACK]


# ── 동시성(서버 DB) ──────────────────────────────────────────────────────


# 동시 다수는 PG 칸에서(#67-7). MySQL 은 요청마다 새 연결 비용이 커서
# 36회면 CPU 한도를 넘는다 — 한 라운드만.
THREADS = 12  # PG 연결 수(기본 100)를 넘지 않는다.


@pytest.mark.skipif(connection.vendor == "sqlite", reason="행 잠금은 서버 DB 에서만 시험한다")
@pytest.mark.django_db(transaction=True)
def test_concurrent_refresh_only_one_wins() -> None:
    """같은 리프레시로 동시 다수(라운드마다 THREADS 개) — 하나만 이기고 나머지는 재사용 감지로
    패밀리를 폐기해, 이긴 쪽이 받은 새 리프레시도 못 쓴다(명세 리뷰 기록 F2, #67-7)."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    owner = member(hanbit, "owner", "owner")
    oauth_client()
    for _ in range(3 if connection.vendor == "postgresql" else 1):
        results = _race_refresh(issue(sign_in(owner.user_id))["refresh_token"])
        assert sorted(status for status, _ in results) == [200] + [400] * (THREADS - 1)
        rotated = next(new for status, new in results if status == 200)
        assert refresh(https(), rotated).status_code == 400


def _race_refresh(token: str) -> list[tuple[int, str]]:
    """THREADS 개 스레드가 한꺼번에 같은 리프레시를 낸다. (상태, 새 리프레시) 목록."""
    results: list[tuple[int, str]] = []
    barrier = threading.Barrier(THREADS)

    def run() -> None:
        barrier.wait()
        try:
            response = refresh(https(), token)
            results.append((response.status_code, response.json().get("refresh_token", "")))
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def extra_claims(user: User, client: OAuthClient) -> dict[str, object]:
    return {"name": user.username, "sub": "forged", "aud": "forged"}


def test_extra_claims_hook_cannot_override_reserved(owner: Membership, app: OAuthClient) -> None:
    from tests.oauth import auth_settings

    with auth_settings(EXTRA_CLAIMS="tests.auth.test_auth_server.extra_claims"):
        tokens = issue(sign_in(owner.user_id), scope="openid booking.read")
    claims = jwt.decode(tokens["id_token"], options={"verify_signature": False})
    assert claims["name"] == "owner"
    assert claims["sub"] == str(owner.user_id)
    assert claims["aud"] == "academy-app"


# ── 비밀번호 변경·재설정 → 리프레시 패밀리 폐기(#59) ─────────────────────────


def test_password_reset_revokes_refresh_family(owner: Membership, app: OAuthClient) -> None:
    from sandcorp_kit.auth.crypto import hash_secret
    from sandcorp_kit.auth.models import PasswordResetToken
    from sandcorp_kit.auth.session import confirm_password_reset
    from sandcorp_kit.core.clock import now

    tokens = issue(sign_in(owner.user_id))
    PasswordResetToken.objects.create(
        user_id=owner.user_id,
        token_hash=hash_secret("reset:reset-token"),
        expires_at=now() + timedelta(minutes=30),
    )
    confirm_password_reset("reset-token", "brand-new-pass-1")
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    family = RefreshTokenFamily.objects.get()
    assert family.revoke_reason == "password_changed"
    event = AuditEvent.objects.get(action="auth.refresh.revoked")
    assert event.meta["reason"] == "password_changed" and event.meta["families"] == 1


def test_password_change_revokes_refresh_family(owner: Membership, app: OAuthClient) -> None:
    user = User.objects.get(pk=owner.user_id)
    user.set_password("old-secret-pass")
    user.save()
    tokens = issue(sign_in(owner.user_id))
    browser = sign_in(owner.user_id)
    reauth = browser.post(
        "/kit/auth/reauth/", {"password": "old-secret-pass"}, content_type="application/json"
    )
    assert reauth.status_code == 204
    changed = browser.post(
        "/kit/auth/password/", {"password": "brand-new-pass-1"}, content_type="application/json"
    )
    assert changed.status_code == 204
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    assert RefreshTokenFamily.objects.get().revoke_reason == "password_changed"


def _revoked_once(tokens: dict[str, str]) -> None:
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    assert RefreshTokenFamily.objects.get().revoke_reason == "password_changed"
    event = AuditEvent.objects.get(action="auth.refresh.revoked")
    assert event.meta == {"reason": "password_changed", "families": 1}


def test_django_setpasswordform_revokes_refresh(owner: Membership, app: OAuthClient) -> None:
    from django.contrib.auth.forms import SetPasswordForm

    tokens = issue(sign_in(owner.user_id))
    user = User.objects.get(pk=owner.user_id)
    form = SetPasswordForm(
        user, {"new_password1": "brand-new-pass-1", "new_password2": "brand-new-pass-1"}
    )
    assert form.is_valid(), form.errors
    form.save()
    _revoked_once(tokens)


def test_admin_password_form_revokes_refresh(owner: Membership, app: OAuthClient) -> None:
    from django.contrib.auth.forms import AdminPasswordChangeForm

    tokens = issue(sign_in(owner.user_id))
    user = User.objects.get(pk=owner.user_id)
    form = AdminPasswordChangeForm(
        user, {"password1": "brand-new-pass-1", "password2": "brand-new-pass-1"}
    )
    assert form.is_valid(), form.errors
    form.save()
    _revoked_once(tokens)


def test_changepassword_command_revokes_refresh(
    owner: Membership, app: OAuthClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from io import StringIO

    from django.core.management import call_command

    tokens = issue(sign_in(owner.user_id))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "brand-new-pass-1")
    username = User.objects.get(pk=owner.user_id).username
    call_command("changepassword", username, stdout=StringIO())
    _revoked_once(tokens)


@pytest.mark.parametrize("unusable", [False, True])
def test_set_password_and_save_revokes_refresh(
    owner: Membership, app: OAuthClient, unusable: bool
) -> None:
    tokens = issue(sign_in(owner.user_id))
    user = User.objects.get(pk=owner.user_id)
    if unusable:
        user.set_unusable_password()
    else:
        user.set_password("brand-new-pass-1")
    user.save()
    _revoked_once(tokens)


def test_user_save_without_password_change_keeps_refresh(
    owner: Membership, app: OAuthClient
) -> None:
    tokens = issue(sign_in(owner.user_id))
    user = User.objects.get(pk=owner.user_id)
    user.first_name = "바뀐 이름"
    user.save()
    User.objects.only("pk").get(pk=owner.user_id).save()  # 미룬 password
    assert RefreshTokenFamily.objects.get().revoked_at is None
    assert refresh(https(), tokens["refresh_token"]).status_code == 200
