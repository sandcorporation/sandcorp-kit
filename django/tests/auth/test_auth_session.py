"""`kit_auth` 세션 로그인 — 잠금·TOTP·최근 인증·재설정·CSRF 경계."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.checks import check_session_cookies
from sandcorp_kit.auth.crypto import decrypt, hash_secret
from sandcorp_kit.auth.models import PasswordResetToken, TotpDevice
from sandcorp_kit.auth.signals import password_changed
from sandcorp_kit.auth.totp import code_at, match_step, step_of
from sandcorp_kit.core.clock import FixedClock, use_clock

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery"


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def kim() -> User:
    return User.objects.create_user("kim", "kim@example.test", PASSWORD)


def _post(client: Client, url: str, body: object, rid: str = "") -> tuple[int, dict[str, object]]:
    headers = {"X-Request-ID": rid} if rid else {}
    response = client.post(url, body, content_type="application/json", headers=headers)
    data = response.json() if response.content else {}
    return response.status_code, data


def _login(client: Client, username: str = "kim", password: str = PASSWORD, rid: str = "") -> int:
    return _post(client, "/kit/auth/login/", {"username": username, "password": password}, rid)[0]


def test_login_cycles_session_and_records(kim: User, clock: FixedClock) -> None:
    client = Client()
    client.get("/kit/auth/session/")  # 익명 세션 없이도
    client.cookies["sessionid"] = "attacker-fixed-id"
    assert _login(client, rid="ok") == 200
    assert client.cookies["sessionid"].value != "attacker-fixed-id"
    me = client.get("/kit/auth/session/").json()
    assert me == {"user": str(kim.pk), "display": "kim", "recent_auth": True, "totp": False}
    event = AuditEvent.objects.get(request_id="ok")
    assert (event.action, event.target_id) == ("auth.login.succeeded", str(kim.pk))


def test_wrong_password_and_unknown_user_look_the_same(kim: User, clock: FixedClock) -> None:
    a = _post(Client(), "/kit/auth/login/", {"username": "kim", "password": "x"}, "bad-1")
    b = _post(Client(), "/kit/auth/login/", {"username": "nobody", "password": "x"}, "bad-2")
    assert a[0] == b[0] == 401
    assert a[1]["error"] == b[1]["error"] == "invalid_credentials"
    reasons = AuditEvent.objects.filter(action="auth.login.failed").values_list("meta", flat=True)
    assert sorted(m["reason"] for m in reasons) == ["bad_password", "bad_password"]


def test_lock_after_five_failures_in_window(kim: User, clock: FixedClock) -> None:
    for i in range(5):
        assert _login(Client(), password="nope", rid=f"f{i}") == 401
    status, body = _post(Client(), "/kit/auth/login/", {"username": "KIM ", "password": PASSWORD})
    assert (status, body["error"]) == (429, "login_locked")
    clock.advance(15 * 60 + 1)  # 창이 지나면 풀린다
    assert _login(Client()) == 200


def test_logout_is_post_only_with_csrf(kim: User, clock: FixedClock) -> None:
    body = {"username": "kim", "password": PASSWORD}
    response = Client(enforce_csrf_checks=True).post("/kit/auth/login/", body)
    assert response.status_code == 403  # 로그인도 CSRF 를 본다(쿠키 없음)
    client = Client()
    assert _login(client) == 200
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = client.cookies
    assert strict.get("/kit/auth/logout/").status_code == 405
    assert strict.post("/kit/auth/logout/").status_code == 403  # CSRF 토큰 없음
    strict.cookies["csrftoken"] = "a" * 32
    response = strict.post("/kit/auth/logout/", headers={"X-CSRFToken": "a" * 32})
    assert response.status_code == 204
    assert strict.get("/kit/auth/session/").status_code == 401


def test_bearer_with_session_cookie_is_rejected(kim: User, clock: FixedClock) -> None:
    client = Client()
    assert _login(client) == 200
    response = client.get("/kit/auth/session/", headers={"Authorization": "Bearer abc"})
    assert (response.status_code, response.json()["error"]) == (400, "ambiguous_credentials")
    # Bearer 만 오면 CSRF 를 보지 않는다 — 판정은 자원 서버(`BearerMiddleware`)가 한다.
    strict = Client(enforce_csrf_checks=True)
    response = strict.post("/kit/auth/logout/", headers={"Authorization": "Bearer abc"})
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")


def test_totp_login_and_replay(kim: User, clock: FixedClock) -> None:
    client = Client()
    assert _login(client) == 200
    status, setup = _post(client, "/kit/auth/totp/", {})
    assert status == 201
    secret = str(setup["secret"])
    device = TotpDevice.objects.get(user=kim)
    assert secret not in device.secret_encrypted
    assert decrypt(device.secret_encrypted).decode() == secret
    code = code_at(secret, step_of(clock.now()))
    assert _post(client, "/kit/auth/totp/confirm/", {"code": code})[0] == 204

    fresh = Client()
    assert _post(fresh, "/kit/auth/login/", {"username": "kim", "password": PASSWORD}) == (
        200,
        {"status": "totp_required"},
    )
    assert fresh.get("/kit/auth/session/").status_code == 401  # 아직 로그인 아님
    assert _post(fresh, "/kit/auth/login/totp/", {"code": code})[0] == 401  # 확인 때 쓴 칸
    clock.advance(30)
    code = code_at(secret, step_of(clock.now()))
    assert _post(fresh, "/kit/auth/login/totp/", {"code": code})[0] == 200
    assert fresh.get("/kit/auth/session/").json()["totp"] is True


def test_sensitive_actions_need_recent_auth(kim: User, clock: FixedClock) -> None:
    client = Client()
    assert _login(client) == 200
    clock.advance(10 * 60 + 1)
    status, body = _post(client, "/kit/auth/password/", {"password": "new-secret-pass"})
    assert (status, body["error"]) == (401, "reauth_required")
    assert _post(client, "/kit/auth/reauth/", {"password": "wrong"})[0] == 401
    assert _post(client, "/kit/auth/reauth/", {"password": PASSWORD})[0] == 204
    other = Client()
    assert _login(other) == 200
    assert _post(client, "/kit/auth/password/", {"password": "new-secret-pass"})[0] == 204
    assert client.get("/kit/auth/session/").status_code == 200  # 바꾼 세션은 남는다
    assert other.get("/kit/auth/session/").status_code == 401  # 다른 세션은 끊긴다


def test_password_reset_link(kim: User, clock: FixedClock) -> None:
    changed: list[object] = []

    def on_change(user: User, **_: object) -> None:
        changed.append(user)

    password_changed.connect(on_change)
    try:
        other = Client()
        assert _login(other) == 200
        assert _post(Client(), "/kit/auth/password/reset/", {"email": "KIM@example.test"}) == (
            202,
            {"status": "sent"},
        )
        assert _post(Client(), "/kit/auth/password/reset/", {"email": "no@example.test"}) == (
            202,
            {"status": "sent"},
        )
        assert len(mail.outbox) == 1
        token = mail.outbox[0].body.split("?token=")[1].split()[0]
        row = PasswordResetToken.objects.get()
        assert row.token_hash == hash_secret("reset:" + token) and token not in row.token_hash

        body = {"token": token, "password": "brand-new-pass"}
        clock.advance(30 * 60 + 1)
        assert _post(Client(), "/kit/auth/password/reset/confirm/", body)[1]["error"] == (
            "invalid_token"
        )
        clock.advance(-2)
        assert _post(Client(), "/kit/auth/password/reset/confirm/", body)[0] == 204
        assert _post(Client(), "/kit/auth/password/reset/confirm/", body)[0] == 400  # 1회
        assert other.get("/kit/auth/session/").status_code == 401
        assert _login(Client(), password="brand-new-pass") == 200
        assert changed == [kim]
    finally:
        password_changed.disconnect(on_change)


def test_totp_reset_over_confirmed_device_is_recorded(kim: User, clock: FixedClock) -> None:
    """확인된 TOTP 위에 새로 설정하면 기존 것이 꺼진다 — `auth.totp.disabled` 로 남긴다(#67-4)."""
    client = Client()
    assert _login(client) == 200
    assert _post(client, "/kit/auth/totp/", {})[0] == 201
    assert not AuditEvent.objects.filter(action="auth.totp.disabled").exists()  # 확인 전 덮기
    _, setup = _post(client, "/kit/auth/totp/", {})
    code = code_at(str(setup["secret"]), step_of(clock.now()))
    assert _post(client, "/kit/auth/totp/confirm/", {"code": code})[0] == 204
    assert _post(client, "/kit/auth/totp/", {})[0] == 201
    reset = AuditEvent.objects.get(action="auth.totp.disabled")
    assert (reset.target_id, reset.meta.get("reason")) == (str(kim.pk), "reset")


def test_totp_window_rules() -> None:
    secret = "JBSWY3DPEHPK3PXP"
    at = datetime(2026, 3, 1, tzinfo=UTC)
    now = step_of(at)
    assert match_step(secret, code_at(secret, now - 1), at, -1) == now - 1
    assert match_step(secret, code_at(secret, now + 2), at, -1) is None
    assert match_step(secret, code_at(secret, now), at, now) is None
    assert match_step(secret, "12345", at, -1) is None


def test_cookie_checks() -> None:
    assert check_session_cookies() == []
    middleware = [m for m in settings.MIDDLEWARE if "CredentialBoundary" not in m]
    with override_settings(SESSION_COOKIE_SAMESITE="None", MIDDLEWARE=middleware):
        assert [m.id for m in check_session_cookies()] == ["kit_auth.W003", "kit_auth.W005"]
