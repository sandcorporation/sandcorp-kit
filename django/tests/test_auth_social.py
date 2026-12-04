"""`kit_auth` 소셜 — 연결·해제(최근 인증)·가입 정책·TOTP·JWKS 캐시·다음 주소."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import User
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import JwksCache
from sandcorp_kit.auth.models import ExternalIdentity, TotpDevice
from sandcorp_kit.auth.social import SocialProfile, kakao_profile, naver_profile
from sandcorp_kit.auth.testing import FakeProviders
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.social import callback, fake_providers, social_login, start

pytestmark = pytest.mark.django_db
PASSWORD = "correct-horse-battery"


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def fakes(clock: FixedClock) -> Iterator[FakeProviders]:
    with fake_providers() as value:
        yield value


@pytest.fixture
def kim() -> User:
    return User.objects.create_user("kim", "kim@example.test", PASSWORD)


def _signed_in(kim: User) -> Client:
    client = Client()
    client.post("/kit/auth/login/", {"username": "kim", "password": PASSWORD}, "application/json")
    return client


def _security(reason: str) -> bool:
    return AuditEvent.objects.filter(kind="security", meta__reason=reason).exists()


def test_link_then_sign_in_and_list(kim: User, fakes: FakeProviders, clock: FixedClock) -> None:
    client = _signed_in(kim)
    response = social_login(client, fakes, "google", "g-1", intent="link", email="k@gmail.test")
    assert response.json() == {"status": "linked", "provider": "google"}
    assert AuditEvent.objects.filter(action="auth.identity.linked", target_id=str(kim.pk)).exists()
    items = client.get("/kit/auth/social/identities/").json()["items"]
    assert [(i["provider"], i["email"]) for i in items] == [("google", "k@gmail.test")]

    fresh = Client()
    assert social_login(fresh, fakes, "google", "g-1").json()["status"] == "ok"
    me = fresh.get("/kit/auth/session/").json()
    assert (me["display"], me["recent_auth"]) == ("kim", True)
    logins = AuditEvent.objects.filter(action="auth.login.succeeded")  # 같은 FixedClock 시각
    assert sorted(e.meta["method"] for e in logins) == ["password", "social:google"]


def test_link_needs_recent_auth(kim: User, fakes: FakeProviders, clock: FixedClock) -> None:
    client = _signed_in(kim)
    clock.advance(10 * 60 + 1)
    response = client.get("/kit/auth/social/kakao/start/", {"intent": "link"})
    assert (response.status_code, response.json()["error"]) == (401, "reauth_required")
    assert Client().get("/kit/auth/social/kakao/start/", {"intent": "link"}).status_code == 401


def test_link_refuses_identity_of_another_user(
    kim: User, fakes: FakeProviders, clock: FixedClock
) -> None:
    lee = User.objects.create_user("lee", "lee@example.test", "pw")
    ExternalIdentity.objects.create(
        user=lee, provider="naver", provider_sub="n-1", linked_at=clock.now()
    )
    response = social_login(_signed_in(kim), fakes, "naver", "n-1", intent="link")
    assert (response.status_code, response.json()["error"]) == (409, "identity_in_use")
    assert ExternalIdentity.objects.get(provider_sub="n-1").user == lee
    assert _security("in_use")


def test_unlink_rules(kim: User, fakes: FakeProviders, clock: FixedClock) -> None:
    client = _signed_in(kim)
    social_login(client, fakes, "kakao", "1001", intent="link")
    identity = ExternalIdentity.objects.get(user=kim)

    clock.advance(10 * 60 + 1)
    url = f"/kit/auth/social/identities/{identity.pk}/"
    assert client.delete(url).json()["error"] == "reauth_required"
    client.post("/kit/auth/reauth/", {"password": PASSWORD}, "application/json")

    # 비밀번호가 없으면 마지막 신원은 끊지 못한다.
    kim.set_unusable_password()
    kim.save()
    client.force_login(kim)
    session = client.session
    session["kit_auth_at"] = clock.now().timestamp()
    session.save()
    response = client.delete(url)
    assert (response.status_code, response.json()["error"]) == (409, "last_identity")

    social_login(client, fakes, "naver", "n-kim", intent="link")
    assert client.delete(url).status_code == 204
    assert list(ExternalIdentity.objects.values_list("provider", flat=True)) == ["naver"]
    assert AuditEvent.objects.filter(action="auth.identity.unlinked").count() == 1
    other = ExternalIdentity.objects.create(
        user=User.objects.create_user("lee"),
        provider="google",
        provider_sub="g",
        linked_at=clock.now(),
    )
    assert client.delete(f"/kit/auth/social/identities/{other.pk}/").status_code == 404


def test_first_login_is_refused_without_policy(
    kim: User, fakes: FakeProviders, clock: FixedClock
) -> None:
    client = Client()
    response = social_login(client, fakes, "google", "g-new", email="kim@example.test")
    assert (response.status_code, response.json()["error"]) == (401, "identity_not_linked")
    assert _security("same_email")  # 같은 이메일이어도 자동으로 합치지 않는다
    assert not ExternalIdentity.objects.exists()
    social_login(client, fakes, "naver", "n-new", email="nobody@example.test")
    assert _security("not_linked")


def make_user(profile: SocialProfile) -> User | None:
    if not profile.email_verified:
        return None
    return User.objects.create_user(f"{profile.provider}-{profile.sub}", profile.email)


@override_settings(
    SANDCORP_KIT={
        "AUTH": {
            "ON_FIRST_SOCIAL_LOGIN": "tests.test_auth_social.make_user",
            "PROVIDERS": {"google": {"client_id": "demo-google", "client_secret": "demo"}},
        }
    }
)
def test_first_login_policy_creates_user(fakes: FakeProviders) -> None:
    client = Client()
    response = social_login(client, fakes, "google", "g-9", email="new@example.test")
    assert response.json()["status"] == "ok"
    identity = ExternalIdentity.objects.select_related("user").get()
    assert (identity.user.username, identity.email_verified) == ("google-g-9", True)
    # 정책이 거부하면(이메일 미확인) 만들지 않는다.
    fakes.tamper["id_token"] = {"email_verified": False}
    assert social_login(Client(), fakes, "google", "g-10").status_code == 401


def test_totp_user_still_needs_code(kim: User, fakes: FakeProviders) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="kakao", provider_sub="1001", linked_at=datetime.now(UTC)
    )
    TotpDevice.objects.create(user=kim, secret_encrypted="x", confirmed=True)
    client = Client()
    assert social_login(client, fakes, "kakao", "1001").json()["status"] == "totp_required"
    assert client.get("/kit/auth/session/").status_code == 401


def test_inactive_user_is_refused(kim: User, fakes: FakeProviders) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="naver", provider_sub="n", linked_at=datetime.now(UTC)
    )
    kim.is_active = False
    kim.save()
    assert social_login(Client(), fakes, "naver", "n").status_code == 401
    assert _security("inactive")


def test_next_only_same_host(kim: User, fakes: FakeProviders) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="naver", provider_sub="n", linked_at=datetime.now(UTC)
    )
    client = Client()
    url = start(client, "naver", next_url="/admin/")
    response = callback(client, "naver", fakes.authorize(url, sub="n"))
    assert (response.status_code, response["Location"]) == (302, "/admin/")
    url = start(client, "naver", next_url="https://evil.example/")
    assert callback(client, "naver", fakes.authorize(url, sub="n")).status_code == 200


EVIL_NEXT = (
    "//evil.example/",
    "/\\evil.example/",
    "\\\\evil.example/",
    "http://evil.example/",
    "javascript:alert(1)",
    "/\t/evil.example/",
    "/ok\n",
)


@pytest.mark.parametrize("evil", EVIL_NEXT)
def test_next_refuses_open_redirect_samples(kim: User, fakes: FakeProviders, evil: str) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="naver", provider_sub="n", linked_at=datetime.now(UTC)
    )
    client = Client()
    url = start(client, "naver", next_url=evil)
    assert client.session["kit_auth.social"]["next"] == ""
    response = callback(client, "naver", fakes.authorize(url, sub="n"))
    assert (response.status_code, "Location" in response) == (200, False)


def test_callback_rechecks_next_from_session(kim: User, fakes: FakeProviders) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="naver", provider_sub="n", linked_at=datetime.now(UTC)
    )
    client = Client()
    url = start(client, "naver", next_url="/admin/")
    session = client.session
    attempt = dict(session["kit_auth.social"])
    attempt["next"] = "//evil.example/"
    session["kit_auth.social"] = attempt
    session.save()
    response = callback(client, "naver", fakes.authorize(url, sub="n"))
    assert (response.status_code, "Location" in response) == (200, False)


def test_start_sends_caps(fakes: FakeProviders) -> None:
    client = Client()
    google, kakao, naver = (start(client, p) for p in ("google", "kakao", "naver"))
    assert "code_challenge_method=S256" in google and "nonce=" in google and "openid" in google
    assert "code_challenge_method=S256" in kakao and "nonce=" not in kakao
    assert "code_challenge" not in naver and "nonce=" not in naver and "state=" in naver
    assert client.get("/kit/auth/social/github/start/").status_code == 404
    assert client.get("/kit/auth/social/google/start/", {"intent": "x"}).status_code == 400


def test_tokens_never_reach_records_or_responses(kim: User, fakes: FakeProviders) -> None:
    ExternalIdentity.objects.create(
        user=kim, provider="kakao", provider_sub="1001", linked_at=datetime.now(UTC)
    )
    client = Client()
    response = social_login(client, fakes, "kakao", "1001")
    social_login(client, fakes, "kakao", "1001")  # 두 번째도
    fakes.tamper["userinfo_status"] = 401
    failed = social_login(Client(), fakes, "kakao", "1001")
    issued = list(fakes.tokens)
    dumped = (
        str(list(AuditEvent.objects.values())) + response.content.decode() + failed.content.decode()
    )
    assert issued and not any(token in dumped for token in issued)


def test_profile_parsers() -> None:
    assert kakao_profile({"id": 7, "kakao_account": {"email": "a@b", "is_email_valid": True}}) == (
        SocialProfile("kakao", "7", "a@b", False, "")
    )
    with pytest.raises(ValueError):
        kakao_profile({"id": True})
    with pytest.raises(ValueError):
        naver_profile({"resultcode": "00", "response": {"id": ""}})


def test_jwks_cache_keeps_keys_and_limits_refetch(fakes: FakeProviders, clock: FixedClock) -> None:
    calls = fakes.net.resolved  # 받기를 시도할 때마다 이름을 한 번 푼다
    cache = JwksCache("https://www.googleapis.com/oauth2/v3/certs")
    assert cache.key_for("kit-test-rsa-1") is not None
    assert cache.key_for("unknown") is None
    assert cache.key_for("unknown") is None  # 60초 안 재조회 없음
    assert len(calls) == 2
    fakes.net.reply("https://www.googleapis.com/oauth2/v3/certs", fail="connect")
    clock.advance(601)
    assert cache.key_for("kit-test-rsa-1") is not None  # 실패 중에는 옛 키
    assert len(calls) == 3
    assert cache.key_for("kit-test-rsa-1") is not None
    assert len(calls) == 3
