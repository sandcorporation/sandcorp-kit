"""데모 시나리오 — 학원 사내 인증 서버(설정 OIDC 발급자)로 원장이 로그인해 예약을 본다.

발급자는 설정 한 줄(`type: "oidc"`·`issuer`)이고 끝점은 발견 문서에서 읽는다. 허용 훅이 (발급자,
`sub`) 로 들일 사람을 정하며, 미리 연결된 원장만 세션을 받는다.
"""

from datetime import UTC, datetime
from typing import cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings as django_settings
from django.test import Client, override_settings

from sandcorp_kit.auth.discovery import clear_discovery_cache
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeOidcIssuer
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.people import member

pytestmark = pytest.mark.django_db

ISSUER = "https://idp.example.test"


def test_director_signs_in_with_company_idp_and_hook_decides() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    ExternalIdentity.objects.create(
        user=director.user,
        provider="company",
        provider_sub="u-director",
        issuer=ISSUER,
        linked_at=datetime.now(UTC),
    )
    with with_tenant(hanbit):
        Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
    # 훅이 막지 않으면 들어올 수 있는 사람 — 연결이 있다. 훅만이 막는다.
    ExternalIdentity.objects.create(
        user=director.user,
        provider="company",
        provider_sub="u-stranger",
        issuer=ISSUER,
        linked_at=datetime.now(UTC),
    )
    idp = FakeOidcIssuer(ISSUER, "demo-company", "demo-secret")
    kit: dict[str, object] = {**django_settings.SANDCORP_KIT}
    base_auth = cast(dict[str, object], kit.get("AUTH", {}))
    auth: dict[str, object] = {
        **base_auth,
        "PROVIDERS": {"company": idp.config(discover=True)},
        "ALLOW_SOCIAL_LOGIN": "tests.oidc_hooks.allow_kim",
    }
    clear_jwks_caches()
    clear_discovery_cache()
    no_hook = {k: v for k, v in auth.items() if k != "ALLOW_SOCIAL_LOGIN"}
    with use_network(idp.network), override_settings(SANDCORP_KIT={**kit, "AUTH": no_hook}):
        # 대조: 훅이 없으면 연결된 `u-stranger` 도 들어온다 — 아래 거부는 훅 때문이다.
        guest = Client()
        url = guest.get("/kit/auth/social/company/start/").headers["Location"]
        reply = guest.get(
            "/kit/auth/social/company/callback/", idp.authorize(url, sub="u-stranger")
        )
        assert reply.json()["status"] == "ok"
    with use_network(idp.network), override_settings(SANDCORP_KIT={**kit, "AUTH": auth}):
        # 훅이 모르는 사람은 연결이 있어도 세션이 없다.
        outsider = Client()
        url = outsider.get("/kit/auth/social/company/start/").headers["Location"]
        reply = outsider.get(
            "/kit/auth/social/company/callback/", idp.authorize(url, sub="u-stranger")
        )
        assert (reply.status_code, reply.json()["error"]) == (401, "identity_not_linked")
        assert outsider.get("/kit/auth/session/").status_code == 401

    auth["ALLOW_SOCIAL_LOGIN"] = "tests.oidc_hooks.allow_director"
    with use_network(idp.network), override_settings(SANDCORP_KIT={**kit, "AUTH": auth}):
        phone = Client()
        url = phone.get("/kit/auth/social/company/start/").headers["Location"]
        reply = phone.get(
            "/kit/auth/social/company/callback/", idp.authorize(url, sub="u-director")
        )
        assert reply.json()["status"] == "ok"
        listing = phone.get("/api/bookings", headers={"X-Tenant": "hanbit"})
        assert (listing.status_code, len(listing.json()["items"])) == (200, 1)
    clear_jwks_caches()
    clear_discovery_cache()


def test_director_signs_in_with_eddsa_only_idp_without_alg_setting() -> None:
    """EdDSA 로만 서명하는 사내 인증 서버 — `id_token_alg` 없이 발견 문서를 따라 로그인한다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    ExternalIdentity.objects.create(
        user=director.user,
        provider="company",
        provider_sub="u-director",
        issuer=ISSUER,
        linked_at=datetime.now(UTC),
    )
    idp = FakeOidcIssuer(ISSUER, "demo-company", "demo-secret", id_token_alg="EdDSA")
    kit: dict[str, object] = {**django_settings.SANDCORP_KIT}
    auth: dict[str, object] = {
        **cast(dict[str, object], kit.get("AUTH", {})),
        "PROVIDERS": {"company": idp.config(discover=True)},
    }
    clear_jwks_caches()
    clear_discovery_cache()
    with use_network(idp.network), override_settings(SANDCORP_KIT={**kit, "AUTH": auth}):
        phone = Client()
        url = phone.get("/kit/auth/social/company/start/").headers["Location"]
        reply = phone.get(
            "/kit/auth/social/company/callback/", idp.authorize(url, sub="u-director")
        )
        assert reply.json()["status"] == "ok"
        assert phone.get("/kit/auth/session/").status_code == 200
    clear_jwks_caches()
    clear_discovery_cache()
