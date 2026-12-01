"""데모 시나리오 — 학원 앱이 키트 인가 서버에서 토큰을 받아 예약 API 를 부른다.

원장이 로그인 → 앱이 authorize(PKCE·resource) → token → `/api/bookings` 200 → 리프레시 →
원장이 동의 목록에서 앱을 철회 → 같은 토큰이 바로 401. 서명 키는 시험 고정 키.
"""

import io

import pytest
from booking.models import Booking, Course, Student
from django.contrib.auth.forms import SetPasswordForm
from django.core.management import call_command

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.oauth import (
    CALLBACK,
    auth_settings,
    authorize_params,
    exchange,
    https,
    issue,
    oauth_client,
    redirect_query,
    refresh,
    sign_in,
)
from tests.people import member

pytestmark = pytest.mark.django_db


def _manage(*args: str) -> str:
    out = io.StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


def test_partner_app_gets_token_reads_bookings_and_is_revoked() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    with with_tenant(hanbit):
        Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name="가상 학생 1", phone="010-0000-0001"),
        )
    # 운영자가 앱을 등록한다(공개 클라이언트, 제3자라 동의 화면이 뜬다)
    _manage(
        "kit_clients", "add", "partner-app", "--redirect-uri", CALLBACK, "--scope", "booking.read"
    )
    assert OAuthClient.objects.get(client_id="partner-app").allowed_scopes == ["booking.read"]

    browser = https(**{"X-Tenant": "hanbit"})
    browser.force_login(director.user)
    verifier = "demo-verifier-" + "x" * 40
    params = authorize_params(verifier, client_id="partner-app")
    assert browser.get("/oauth/authorize", params).status_code == 200  # 동의 화면
    query = "?" + "&".join(f"{k}={v}" for k, v in params.items())
    code = redirect_query(browser.post("/oauth/authorize" + query, {"decision": "allow"}))["code"]
    tokens = exchange(https(), code, verifier, client_id="partner-app").json()

    api = https(Authorization=f"Bearer {tokens['access_token']}", **{"X-Tenant": "hanbit"})
    listed = api.get("/api/bookings")
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    # 토큰에 없는 스코프(쓰기)는 거부
    booking_id = listed.json()["items"][0]["id"]
    assert (
        api.patch(f"/api/bookings/{booking_id}", {}, content_type="application/json").status_code
        == 403
    )

    rotated = refresh(https(), tokens["refresh_token"], client_id="partner-app")
    assert rotated.status_code == 200
    fresh = rotated.json()["access_token"]

    consent_id = browser.get("/oauth/consents").json()["items"][0]["id"]
    assert browser.post(f"/oauth/consents/{consent_id}/revoke").status_code == 204
    for value in (tokens["access_token"], fresh):
        revoked = https(Authorization=f"Bearer {value}", **{"X-Tenant": "hanbit"})
        assert revoked.get("/api/bookings").status_code == 401


def test_key_commands_rotate_and_revoke() -> None:
    install_test_keys()
    assert "active EdDSA" in _manage("kit_keys", "rotate", "EdDSA")
    assert "revoked EdDSA kit-test-ed25519-1" in _manage("kit_keys", "revoke", "kit-test-ed25519-1")
    listing = _manage("kit_keys", "list")
    assert "revoked EdDSA kit-test-ed25519-1" in listing
    assert "PRIVATE" not in listing


def test_confidential_client_secret_shown_once_and_hashed() -> None:
    out = _manage("kit_clients", "add", "backoffice", "--redirect-uri", CALLBACK, "--confidential")
    secret = out.split("client_secret ")[1].split()[0]
    row = OAuthClient.objects.get(client_id="backoffice")
    assert secret not in row.secret_hash
    assert "booking.update" in _manage("kit_clients", "allow-scope", "backoffice", "booking.update")
    assert secret not in _manage("kit_clients", "list")
    assert "disabled backoffice" in _manage("kit_clients", "disable", "backoffice")


def test_password_change_outside_kit_revokes_app_refresh() -> None:
    """원장이 Django 비밀번호 폼으로 비밀번호를 바꾸면 앱의 리프레시가 끊긴다(#59)."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    oauth_client()
    tokens = issue(sign_in(director.user_id), scope="booking.read")

    form = SetPasswordForm(
        director.user, {"new_password1": "new-director-pass", "new_password2": "new-director-pass"}
    )
    assert form.is_valid(), form.errors
    form.save()

    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    revoked = AuditEvent.objects.get(action="auth.refresh.revoked")
    assert (revoked.target_id, revoked.meta["reason"]) == (
        str(director.user_id),
        "password_changed",
    )


def test_operator_turns_authorization_server_off_and_on() -> None:
    """운영자가 `MODES` 에서 인가 서버를 빼면 앱 토큰·끝점이 멈추고, 세션 로그인은 그대로다(#66)."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "owner")
    oauth_client()
    browser = sign_in(director.user_id)
    tokens = issue(browser, scope="booking.read")
    app = https(Authorization=f"Bearer {tokens['access_token']}", **{"X-Tenant": "hanbit"})
    assert app.get("/api/bookings").status_code == 200

    with auth_settings(MODES=["session", "resource_server"]):
        assert app.get("/api/bookings").status_code == 401  # 키트 자신의 토큰 불신
        assert browser.get("/oauth/authorize", authorize_params("v" * 43)).status_code == 404
        assert https().get("/.well-known/oauth-authorization-server").status_code == 404
        assert browser.get("/kit/auth/session/").status_code == 200  # 세션은 켜 둔 그대로

    with auth_settings(MODES=["authorization_server", "resource_server"]):
        assert browser.get("/kit/auth/session/").status_code == 404  # 세션 HTTP 를 뺐다
        assert app.get("/api/bookings").status_code == 200
