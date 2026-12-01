"""데모 시나리오 — 원장이 네이버 계정을 잇고, 다음 날 네이버로 로그인해 예약을 본다. 연결을 끊는다.

가짜 네이버·카카오(녹화 고정본 재생)로 돌고, 브라우저처럼 CSRF 를 검사한다.
"""

from datetime import UTC, datetime

import pytest
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeProviders
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from tests.people import member
from tests.social import RECORDED, clients, fake_providers, social_login

pytestmark = pytest.mark.django_db

PASSWORD = "director-pass-1234"


def _browser() -> tuple[Client, dict[str, str]]:
    client = Client(enforce_csrf_checks=True)
    assert client.get("/kit/auth/csrf/").status_code == 204
    return client, {"X-CSRFToken": client.cookies["csrftoken"].value, "X-Tenant": "hanbit"}


def test_director_links_naver_and_signs_in_with_it() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    director.user.set_password(PASSWORD)
    director.user.save()
    with with_tenant(hanbit):
        Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )

    with fake_providers() as fakes:
        # 아직 연결 전 — 네이버로는 들어오지 못한다(같은 사람이라도 자동으로 합치지 않는다).
        stranger, _ = _browser()
        refused = social_login(stranger, fakes, "naver", "n-director")
        assert (refused.status_code, refused.json()["error"]) == (401, "identity_not_linked")

        browser, headers = _browser()
        login = {"username": "director", "password": PASSWORD}
        assert (
            browser.post(
                "/kit/auth/login/", login, content_type="application/json", headers=headers
            ).status_code
            == 200
        )
        linked = social_login(browser, fakes, "naver", "n-director", intent="link", name="원장")
        assert linked.json()["status"] == "linked"

        phone, phone_headers = _browser()
        assert social_login(phone, fakes, "naver", "n-director").json()["status"] == "ok"
        listing = phone.get("/api/bookings", headers=phone_headers)
        assert listing.status_code == 200
        assert len(listing.json()["items"]) == 1

        # 끊기는 DELETE — CSRF 없이 거부, 있으면 끊긴다.
        identity = ExternalIdentity.objects.get(user=director.user)
        url = f"/kit/auth/social/identities/{identity.pk}/"
        assert phone.delete(url, headers={"X-Tenant": "hanbit"}).status_code == 403
        phone_headers["X-CSRFToken"] = phone.cookies["csrftoken"].value
        assert phone.delete(url, headers=phone_headers).status_code == 204
        assert social_login(Client(), fakes, "naver", "n-director").status_code == 401


def test_kakao_profile_host_resolving_to_private_address_is_never_reached() -> None:
    """카카오 사용자 정보 이름이 사내 주소로 풀리면(DNS 오염·설정 실수) 액세스 토큰이 나가지
    않는다 — 연결 0, 로그인은 실패 응답(지금 그대로 `social_login_failed`)."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    ExternalIdentity.objects.create(
        user=director.user, provider="kakao", provider_sub="2002", linked_at=datetime.now(UTC)
    )
    net = FakeNetwork({"kapi.kakao.com": ["10.20.0.5"]})
    fakes = FakeProviders(RECORDED, clients(), net=net)
    clear_jwks_caches()
    with use_network(fakes.network):
        browser, _ = _browser()
        response = social_login(browser, fakes, "kakao", "2002")
    assert (response.status_code, response.json()["error"]) == (400, "social_login_failed")
    assert [call.host for call in net.calls] == ["kauth.kakao.com"]  # 토큰 교환만 나갔다
    failed = AuditEvent.objects.get(kind="security", action="auth.login.failed")
    assert failed.meta["reason"] == "social_profile"
    assert browser.get("/kit/auth/session/").status_code == 401
