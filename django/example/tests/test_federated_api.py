"""데모 시나리오 — 본사 IdP 토큰으로 강사 앱과 정산 봇이 예약 API 를 부른다.

가짜 IdP(`FakeIssuer`)가 서명한 at+jwt. 강사는 위임 스코프(토큰 ∩ 역할)만큼, 봇은 배정받은 역할만큼.
"""

import copy
from datetime import UTC, datetime
from io import StringIO
from typing import Any, cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings
from django.core.management import call_command
from django.test import Client, override_settings

from sandcorp_kit.auth import clients
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core import ops
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp import MCP_RESOURCE, post, rpc
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
CLI = ops.system_principal("cli:example", "cli")


def test_teacher_app_and_settlement_bot_call_the_api() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    Tenant.objects.create(slug="daon", name="다온 영어학원")
    teacher = member(hanbit, "teacher", "staff")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
    FederatedSubject.objects.create(
        iss="https://idp.academy.test", sub="hq-7", user=teacher.user, created_at=datetime.now(UTC)
    )
    clients.register_client(
        ISS, "settlement-bot", "viewer", tenant=hanbit, name="정산 봇", principal=CLI
    )
    clients.remove_role(ISS, "settlement-bot", "viewer", tenant=hanbit, principal=CLI)
    idp = FakeIssuer(
        "https://idp.academy.test",
        "https://idp.academy.test/.well-known/jwks.json",
        audience="https://api.academy.test/api",
        tenant_claim="academy",
    )
    clear_jwks_caches()
    api = Client()
    with use_network(idp.network):
        app = {
            "Authorization": "Bearer " + idp.token("hq-7", scope="booking.read", tenant="hanbit")
        }
        listing = api.get("/api/bookings", headers=app)
        assert (listing.status_code, len(listing.json()["items"])) == (200, 1)
        # 토큰에 없는 스코프는 역할이 있어도 못 쓴다(강사 역할엔 booking.update 가 있다).
        patch = api.patch(
            f"/api/bookings/{booking.pk}", {"memo": "x"}, "application/json", headers=app
        )
        assert patch.status_code == 403
        # 다른 학원 토큰을 들고 남의 학원을 고르면 거부.
        assert api.get("/api/bookings", headers=app | {"X-Tenant": "daon"}).status_code == 400

        bot_token = idp.token(
            "settlement-bot", client_id="settlement-bot", scope="booking.read", tenant="hanbit"
        )
        robot = {"Authorization": f"Bearer {bot_token}"}
        assert api.get("/api/bookings", headers=robot).status_code == 403
        clients.register_client(ISS, "settlement-bot", "viewer", tenant=hanbit, principal=CLI)
        assert api.get("/api/bookings", headers=robot).status_code == 200

        expired = idp.token("hq-7", scope="booking.read", tenant="hanbit", lifetime=-60)
        refused = api.get("/api/bookings", headers={"Authorization": f"Bearer {expired}"})
        assert refused.status_code == 401
        assert "resource_metadata=" in refused["WWW-Authenticate"]
    clear_jwks_caches()


def test_auth_server_machine_token_calls_api_and_mcp() -> None:
    """#187 — sandcorp-auth 의 기계 토큰(`sub=client:<id>`, `acct=machine`, 헤더 `typ=JWT`).

    모양 출처: sandcorporation/sandcorp-auth `backend/tests/test_machine_clients.py`·
    `backend/services/machine_clients.py`·`docs/resource-server-token-validation.md` 12절.
    클라이언트 principal 로 매핑되어 `/api` 와 `/mcp` 가 200, 사칭 꼴(`client_id` 불일치)은 401.
    """
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    clients.register_client(ISS, "Zf3k-smoke", "viewer", tenant=hanbit, principal=CLI)
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(list[dict[str, object]], cast(dict[str, object], kit["AUTH"])["TRUSTED_ISSUERS"])[0][
        "typ"
    ] = ["at+jwt", "JWT"]
    idp = FakeIssuer(
        ISS,
        "https://idp.academy.test/.well-known/jwks.json",
        audience="https://api.academy.test/api",
        tenant_claim="academy",
    )
    where = {"X-Tenant": "hanbit"}

    def machine(client_id: str, sub: str, **claims: Any) -> str:
        return idp.token(
            sub, client_id=client_id, scope="booking.read", typ="JWT", acct="machine", **claims
        )

    def bearer(token: str) -> dict[str, str]:
        return where | {"Authorization": f"Bearer {token}"}

    clear_jwks_caches()
    api = Client()
    with override_settings(SANDCORP_KIT=kit), use_network(idp.network):
        real = machine("Zf3k-smoke", "client:Zf3k-smoke")
        assert api.get("/api/bookings", headers=bearer(real)).status_code == 200
        # MCP 는 자기 자원 URI(`aud`)의 토큰만 받는다.
        mcp = machine("Zf3k-smoke", "client:Zf3k-smoke", aud=MCP_RESOURCE)
        listing = rpc("tools/call", {"name": "list_bookings", "arguments": {}})
        assert post(api, listing, token=mcp, **where).status_code == 200
        # 사칭: `client:` 만 흉내 내고 `client_id` 는 다른 클라이언트의 것.
        spoof = machine("someone-else", "client:Zf3k-smoke")
        assert api.get("/api/bookings", headers=bearer(spoof)).status_code == 401
    clear_jwks_caches()


def test_hq_token_waits_for_its_not_before() -> None:
    """본사가 수업 시작부터 쓰라고 `nbf` 를 단 토큰(#67) — 그 전엔 401, 시각이 되면 200."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher", "staff")
    FederatedSubject.objects.create(
        iss="https://idp.academy.test", sub="hq-7", user=teacher.user, created_at=datetime.now(UTC)
    )
    idp = FakeIssuer(
        "https://idp.academy.test",
        "https://idp.academy.test/.well-known/jwks.json",
        audience="https://api.academy.test/api",
        tenant_claim="academy",
    )
    clear_jwks_caches()
    clock = FixedClock(datetime(2026, 3, 2, 8, 50, tzinfo=UTC))
    with use_network(idp.network), use_clock(clock):
        starts = int(clock.now().timestamp()) + 600  # 10분 뒤 수업 시작
        token = idp.token("hq-7", scope="booking.read", tenant="hanbit", lifetime=3600, nbf=starts)
        app = {"Authorization": f"Bearer {token}"}
        early = Client().get("/api/bookings", headers=app)
        assert early.status_code == 401
        assert "resource_metadata=" in early["WWW-Authenticate"]
        clock.advance(600)
        assert Client().get("/api/bookings", headers=app).status_code == 200
    clear_jwks_caches()


def test_operator_manages_a_service_client_with_the_command() -> None:
    """운영자가 `kit_clients federated` 로 정산 봇을 등록·끄기·켜기·역할 해제한다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    with with_tenant(hanbit):
        Course.objects.create(name="수학 1반")
    idp = FakeIssuer(
        ISS,
        "https://idp.academy.test/.well-known/jwks.json",
        audience="https://api.academy.test/api",
        tenant_claim="academy",
    )
    clear_jwks_caches()
    bot = {
        "Authorization": "Bearer "
        + idp.token("report-bot", client_id="report-bot", scope="booking.read", tenant="hanbit")
    }

    def kit(*args: str) -> str:
        out = StringIO()
        call_command("kit_clients", "federated", *args, stdout=out)
        return out.getvalue().strip()

    api = Client()
    with use_network(idp.network):
        assert api.get("/api/bookings", headers=bot).status_code == 401  # 등록 전
        assert kit("add", ISS, "report-bot", "viewer", "--tenant", "hanbit", "--name", "보고서 봇")
        assert api.get("/api/bookings", headers=bot).status_code == 200
        kit("disable", ISS, "report-bot")
        assert api.get("/api/bookings", headers=bot).status_code == 401
        kit("enable", ISS, "report-bot")
        assert api.get("/api/bookings", headers=bot).status_code == 200
        kit("remove-role", ISS, "report-bot", "viewer", "--tenant", "hanbit")
        assert api.get("/api/bookings", headers=bot).status_code == 403
    clear_jwks_caches()
