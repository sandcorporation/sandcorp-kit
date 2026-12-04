"""`AUTH["TRUSTED_ISSUERS"][i]["scope_map"]` + `AccessToken.raw_scopes`(#123).

입구마다: `validate_access_token` 직접, `BearerMiddleware`→`authenticate` 가 만든 주체,
뷰 데코레이터(`require_scope`)·`check()`, MCP `tools/list`·`tools/call`.
"""

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, RequestFactory, override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import authenticate
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import (
    TokenRejected,
    parse_scope_map,
    trusted_issuers,
    validate_access_token,
)
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import TOKEN_PRINCIPAL_ATTR
from sandcorp_kit.perm.check import check
from tests.mcp_helpers import post, rpc
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"
OTHER_ISS = "https://idp.other.test"
SCOPE_MAP = {"admin": ["booking.*"], "editor": "booking.update"}


def _kit(scope_map: object = SCOPE_MAP, *, other: bool = False) -> dict[str, object]:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    issuers = cast(list[dict[str, object]], cast(dict[str, object], kit["AUTH"])["TRUSTED_ISSUERS"])
    issuers[:] = issuers[:1]
    if scope_map is None:
        issuers[0].pop("scope_map", None)
    else:
        issuers[0]["scope_map"] = scope_map
    if other:
        issuers.append({"iss": OTHER_ISS, "jwks_uri": OTHER_ISS + "/jwks", "audience": AUD})
    return kit


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        issuer = FakeIssuer(ISS, JWKS, audience=AUD, tenant_claim="academy")
        clear_jwks_caches()
        with use_network(issuer.network), override_settings(SANDCORP_KIT=_kit()):
            yield issuer
        clear_jwks_caches()


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def teacher(hanbit: Tenant) -> None:
    membership = member(hanbit, "teacher", "staff")
    FederatedSubject.objects.create(
        iss=ISS, sub="idp-teacher", user=membership.user, created_at=now()
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_validate_maps_scopes_and_keeps_the_original(idp: FakeIssuer) -> None:
    token = idp.token("idp-teacher", scope="admin login extra.thing", tenant="hanbit")
    access = validate_access_token(token)
    assert access.scopes == {"booking.*", "login", "extra.thing"}  # 미매핑은 그대로
    assert access.raw_scopes == {"admin", "login", "extra.thing"}  # 발급자가 준 원본
    assert access.claims["scope"] == "admin login extra.thing"  # claims 는 원본 그대로
    assert validate_access_token(idp.token("s", scope="editor")).scopes == {"booking.update"}


def test_validate_without_map_is_unchanged(idp: FakeIssuer) -> None:
    with override_settings(SANDCORP_KIT=_kit(None)):
        access = validate_access_token(idp.token("s", scope="admin booking.read"))
    assert access.scopes == access.raw_scopes == {"admin", "booking.read"}


def test_map_applies_only_to_its_issuer(idp: FakeIssuer) -> None:
    other = FakeIssuer(OTHER_ISS, OTHER_ISS + "/jwks", audience=AUD, net=idp.net)
    with override_settings(SANDCORP_KIT=_kit(other=True)):
        mine = validate_access_token(idp.token("s", scope="admin"))
        theirs = validate_access_token(other.token("s", scope="admin"))
    assert mine.scopes == {"booking.*"}
    assert theirs.scopes == {"admin"}  # 다른 발급자의 같은 이름 스코프는 건드리지 않는다


def test_empty_scope_stays_empty(idp: FakeIssuer) -> None:
    access = validate_access_token(idp.token("s", scope=""))
    assert access.scopes == access.raw_scopes == frozenset()


def test_rejected_tokens_stay_rejected(idp: FakeIssuer) -> None:
    with pytest.raises(TokenRejected):
        validate_access_token(idp.token("s", scope="admin", lifetime=-60))


# ── 입구: BearerMiddleware → authenticate → 주체 ────────────────────────────────


def test_bearer_middleware_principal_has_mapped_scopes(
    idp: FakeIssuer, teacher: None, hanbit: Tenant
) -> None:
    http = Client()
    admin = idp.token("idp-teacher", scope="admin", tenant="hanbit")
    me = http.get("/kit/perm/me/", headers=_bearer(admin)).json()
    assert "booking.read" in me["scopes"]  # 역할(staff)과 토큰(booking.*)의 교집합
    login_only = idp.token("idp-teacher", scope="login", tenant="hanbit")
    assert http.get("/kit/perm/me/", headers=_bearer(login_only)).json()["scopes"] == []


def test_authenticate_attaches_mapped_principal(
    idp: FakeIssuer, teacher: None, hanbit: Tenant
) -> None:
    request = RequestFactory().get("/api/bookings")
    access = validate_access_token(idp.token("idp-teacher", scope="admin", tenant="hanbit"))
    authenticate(request, access)
    with with_tenant(hanbit):
        principal = cast(Principal, getattr(request, TOKEN_PRINCIPAL_ATTR)())
    assert bool(check(principal, "booking.read"))  # perm.check
    login_only = RequestFactory().get("/api/bookings")
    authenticate(login_only, validate_access_token(idp.token("idp-teacher", scope="login")))
    with with_tenant(hanbit):
        weak = cast(Principal, getattr(login_only, TOKEN_PRINCIPAL_ATTR)())
    assert not check(weak, "booking.read")


def test_view_decorator_follows_the_map(idp: FakeIssuer, teacher: None) -> None:
    http = Client()
    admin = idp.token("idp-teacher", scope="admin", tenant="hanbit")
    assert http.get("/api/bookings", headers=_bearer(admin)).status_code == 200
    login_only = idp.token("idp-teacher", scope="login", tenant="hanbit")
    refused = http.get("/api/bookings", headers=_bearer(login_only))
    assert (refused.status_code, refused.json()["error"]) == (403, "insufficient_scope")


# ── 입구: MCP ──────────────────────────────────────────────────────────────────


def test_mcp_list_and_call_follow_the_map(idp: FakeIssuer, teacher: None) -> None:
    http = Client(headers={"X-Tenant": "hanbit"})
    admin = idp.token("idp-teacher", scope="admin", aud=MCP)
    names = [
        t["name"] for t in post(http, rpc("tools/list"), token=admin).json()["result"]["tools"]
    ]
    assert "list_bookings" in names
    call = rpc("tools/call", {"name": "list_bookings", "arguments": {}})
    assert post(http, call, token=admin).json()["result"]["isError"] is False

    weak = idp.token("idp-teacher", scope="login", aud=MCP)
    weak_names = [
        t["name"] for t in post(http, rpc("tools/list"), token=weak).json()["result"]["tools"]
    ]
    assert "list_bookings" not in weak_names
    refused = post(http, call, token=weak)
    assert refused.status_code == 403
    assert 'error="insufficient_scope"' in refused["WWW-Authenticate"]


# ── 설정 검사 ──────────────────────────────────────────────────────────────────


def _check_ids(scope_map: object) -> set[str | None]:
    with override_settings(SANDCORP_KIT=_kit(scope_map)):
        return {m.id for m in run_checks(include_deployment_checks=False)}


@pytest.mark.parametrize(
    "bad",
    [
        {"admin": ["Booking.Read"]},  # 문법 밖
        {"admin": "admin"},  # 평면 값
        {"admin": []},
        {"admin": 3},
        {"admin": ["booking.read", 7]},
        {"two words": ["booking.read"]},
        {"": ["booking.read"]},
        ["admin"],
    ],
)
def test_bad_scope_map_is_a_check_error(bad: object) -> None:
    assert "kit_auth.E004" in _check_ids(bad)
    with override_settings(SANDCORP_KIT=_kit(bad)), pytest.raises(ImproperlyConfigured):
        trusted_issuers()


def test_good_and_missing_scope_maps_pass_the_check() -> None:
    assert "kit_auth.E004" not in _check_ids(SCOPE_MAP)
    assert "kit_auth.E004" not in _check_ids(None)


def test_parse_accepts_string_and_dedupes() -> None:
    assert parse_scope_map({"a": "booking.read", "b": ["booking.*", "booking.*", "*"]}) == {
        "a": ("booking.read",),
        "b": ("booking.*", "*"),
    }
    assert parse_scope_map(None) == {}
