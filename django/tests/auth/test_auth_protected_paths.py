"""`AUTH["PROTECTED_PATHS"]` — Bearer 검증을 보호 경로로 한정(#126).

입구마다: `BearerMiddleware`(보호·보호 밖·제외 경로), `CredentialBoundary`(세션+Bearer),
`protected_resource_metadata`, MCP 엔드포인트(`mcp/http.py` `_principal`), 접두 경계, 설정 검사.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.core.checks import CheckMessage, run_checks
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.conf import bearer_applies, path_is_protected, protected_paths
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.middleware import CredentialBoundary
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR, BearerMiddleware
from sandcorp_kit.auth.testing import FakeIssuer, install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"
PROTECTED = ["/api", "/mcp"]


def _kit(paths: object = PROTECTED) -> dict[str, object]:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    auth = cast(dict[str, object], kit["AUTH"])
    if paths is None:
        auth.pop("PROTECTED_PATHS", None)
    else:
        auth["PROTECTED_PATHS"] = paths
    return kit


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        issuer = FakeIssuer(ISS, JWKS, audience=AUD, tenant_claim="academy")
        clear_jwks_caches()
        with use_network(issuer.network), override_settings(SANDCORP_KIT=_kit()):
            yield issuer
        clear_jwks_caches()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _expired(idp: FakeIssuer) -> str:
    return idp.token("nobody", scope="booking.read", lifetime=-300)


def _reached(
    response: HttpResponse | None = None,
) -> tuple[Callable[[HttpRequest], HttpResponse], list[HttpRequest]]:
    seen: list[HttpRequest] = []

    def view(request: HttpRequest) -> HttpResponse:
        seen.append(request)
        return response or HttpResponse("ok")

    return view, seen


def _rejected() -> bool:
    return AuditEvent.objects.filter(action="auth.token.rejected").exists()


# ── BearerMiddleware ───────────────────────────────────────────────────────────


def test_protected_path_still_rejects_a_bad_token(idp: FakeIssuer) -> None:
    response = Client().get("/api/bookings", headers=_bearer(_expired(idp)))
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert "resource_metadata=" in response["WWW-Authenticate"]
    assert _rejected()


def test_unprotected_path_ignores_a_bad_token(idp: FakeIssuer) -> None:
    response = Client().get("/healthz", headers=_bearer(_expired(idp)))
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert not _rejected()  # 읽지 않았으니 거절 기록도 없다


def test_unprotected_path_does_not_attach_a_valid_token(idp: FakeIssuer) -> None:
    token = idp.token("someone", scope="booking.read", tenant="hanbit")
    view, seen = _reached()
    response = BearerMiddleware(view)(RequestFactory().get("/healthz", headers=_bearer(token)))
    assert response.status_code == 200
    assert not hasattr(seen[0], ACCESS_TOKEN_ATTR)  # 토큰 속성을 달지 않는다
    assert not _rejected()


@pytest.mark.parametrize(
    ("path", "protected"),
    [
        ("/api", True),
        ("/api/bookings", True),
        ("/api/", True),
        ("/apiary", False),
        ("/apiary/x", False),
        ("/ap", False),
        ("/mcp", True),
        ("/healthz", False),
        ("/", False),
    ],
)
def test_prefix_boundary(idp: FakeIssuer, path: str, protected: bool) -> None:
    view, seen = _reached()
    request = RequestFactory().get(path, headers=_bearer(_expired(idp)))
    response = BearerMiddleware(view)(request)
    assert (response.status_code == 401) is protected
    assert bool(seen) is not protected
    assert bearer_applies(path) is protected


def test_oauth_and_well_known_stay_excluded_even_when_covered(idp: FakeIssuer) -> None:
    with override_settings(SANDCORP_KIT=_kit(["/"])):
        for path in ("/oauth/token", "/.well-known/oauth-protected-resource/api"):
            view, seen = _reached()
            BearerMiddleware(view)(RequestFactory().get(path, headers=_bearer(_expired(idp))))
            assert seen, path
        # 그 밖은 접두 `/` 가 전부 덮는다
        view, seen = _reached()
        BearerMiddleware(view)(RequestFactory().get("/healthz", headers=_bearer(_expired(idp))))
        assert not seen


@pytest.mark.parametrize("paths", [None, []])
def test_no_setting_or_empty_list_is_todays_behaviour(idp: FakeIssuer, paths: object) -> None:
    with override_settings(SANDCORP_KIT=_kit(paths)):
        assert protected_paths() == ()
        response = Client().get("/healthz", headers=_bearer(_expired(idp)))
    assert response.status_code == 401  # 전 경로에서 검증


def test_trailing_slash_prefix_and_root() -> None:
    assert path_is_protected("/api/x", ["/api/"])
    assert path_is_protected("/api", ["/api/"])
    assert not path_is_protected("/apix", ["/api/"])
    assert path_is_protected("/anything", ["/"])
    assert path_is_protected("/b", ["/a", "/b"])


# ── CredentialBoundary ─────────────────────────────────────────────────────────


def _with_session(path: str, token: str) -> HttpRequest:
    request = RequestFactory().get(path, headers=_bearer(token))
    request.COOKIES[settings.SESSION_COOKIE_NAME] = "stale-session"
    return request


def test_session_plus_bearer_is_still_refused_on_protected_paths(idp: FakeIssuer) -> None:
    view, seen = _reached()
    response = CredentialBoundary(view)(_with_session("/api/bookings", _expired(idp)))
    assert response.status_code == 400 and not seen


def test_session_plus_bearer_is_ignored_outside_protected_paths(idp: FakeIssuer) -> None:
    """보호 밖 경로에서는 Bearer 가 없는 것과 같다 — 세션만으로 처리하고 CSRF 면제도 하지 않는다."""
    view, seen = _reached()
    response = CredentialBoundary(view)(_with_session("/healthz", _expired(idp)))
    assert response.status_code == 200 and seen
    assert not hasattr(seen[0], "_dont_enforce_csrf_checks")
    # 같은 요청이 전체 스택으로도 지나간다(400 이 아니다)
    client = Client()
    client.cookies[settings.SESSION_COOKIE_NAME] = "stale-session"
    assert client.get("/healthz", headers=_bearer(_expired(idp))).status_code == 200


def test_bearer_only_csrf_exemption_follows_the_paths(idp: FakeIssuer) -> None:
    for path, exempt in (("/api/bookings", True), ("/healthz", False)):
        view, seen = _reached()
        CredentialBoundary(view)(RequestFactory().get(path, headers=_bearer(_expired(idp))))
        assert hasattr(seen[0], "_dont_enforce_csrf_checks") is exempt, path


# ── 보호 자원 메타데이터 ────────────────────────────────────────────────────────


def test_protected_resource_metadata_is_public_whatever_the_paths(idp: FakeIssuer) -> None:
    url = "/.well-known/oauth-protected-resource/api"
    for paths in (["/mcp"], ["/"], None):
        with override_settings(SANDCORP_KIT=_kit(paths)):
            assert Client().get(url).status_code == 200
            assert Client().get(url, headers=_bearer(_expired(idp))).status_code == 200


# ── MCP 엔드포인트 ──────────────────────────────────────────────────────────────


@pytest.fixture
def mcp_token() -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["booking.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("booking.read",))
    return kit_token(agent.user, app, hanbit, scope="booking.read", resource=MCP)


def test_mcp_endpoint_inside_the_paths_works(mcp_token: str) -> None:
    with override_settings(SANDCORP_KIT=_kit(["/mcp"])):
        response = post(Client(), rpc("ping"), token=mcp_token, **{"X-Tenant": "hanbit"})
    assert response.status_code == 200


def test_mcp_endpoint_outside_the_paths_answers_like_no_token(mcp_token: str) -> None:
    with override_settings(SANDCORP_KIT=_kit(["/api"])):
        valid = post(Client(), rpc("ping"), token=mcp_token, **{"X-Tenant": "hanbit"})
        anonymous = post(Client(), rpc("ping"), token=None, **{"X-Tenant": "hanbit"})
    assert valid.status_code == anonymous.status_code == 401
    assert valid["WWW-Authenticate"] == anonymous["WWW-Authenticate"]
    assert valid.content == anonymous.content


# ── 설정 검사 ──────────────────────────────────────────────────────────────────


def _ids(paths: object) -> set[str | None]:
    with override_settings(SANDCORP_KIT=_kit(paths)):
        return {m.id for m in run_checks(include_deployment_checks=False)}


@pytest.mark.parametrize("bad", ["/api", "api", ["api"], ["/api", 3], [""], 7, {"/api": 1}])
def test_bad_paths_are_a_check_error(bad: object) -> None:
    assert "kit_auth.E003" in _ids(bad)
    with override_settings(SANDCORP_KIT=_kit(bad)), pytest.raises(ImproperlyConfigured):
        protected_paths()


def test_good_paths_pass_and_uncovered_resources_warn() -> None:
    assert not {"kit_auth.E003", "kit_auth.W007"} & _ids(PROTECTED)
    assert not {"kit_auth.E003", "kit_auth.W007"} & _ids(None)
    assert not {"kit_auth.E003", "kit_auth.W007"} & _ids([])
    assert "kit_auth.W007" in _ids(["/api"])  # /mcp 자원이 접두 밖
    assert "kit_auth.W007" not in _ids(["/"])


def _audience_w007(
    paths: object, audience: str, *, modes: tuple[str, ...] = ("session", "resource_server")
) -> list[CheckMessage]:
    """자원 목록 없이 발급자의 `audience` 만 있는 설정."""
    kit = _kit(paths)
    auth = cast(dict[str, object], kit["AUTH"])
    auth.pop("RESOURCES", None)
    auth["MODES"] = list(modes)
    auth["TRUSTED_ISSUERS"] = [{"iss": ISS, "jwks_uri": JWKS, "audience": audience}]
    cast(dict[str, object], kit["MCP"]).pop("RESOURCE", None)
    with override_settings(SANDCORP_KIT=kit):
        return [m for m in run_checks(include_deployment_checks=False) if m.id == "kit_auth.W007"]


def test_issuer_audience_outside_the_paths_warns() -> None:
    (warning,) = _audience_w007(["/mcp"], AUD)
    assert AUD in warning.msg
    assert not _audience_w007(["/api"], AUD)
    assert not _audience_w007(["/api", "/mcp"], AUD)


def test_issuer_audience_is_ignored_when_it_is_not_a_uri_or_the_mode_is_off() -> None:
    assert not _audience_w007(["/mcp"], "api")  # 경로가 없는 식별자 — 경로로 풀 수 없다
    assert not _audience_w007(["/mcp"], AUD, modes=("session",))  # W006 의 몫


def test_federated_subject_untouched_outside_the_paths(idp: FakeIssuer) -> None:
    """보호 밖 경로의 토큰은 읽지 않으므로 연합 주체도 만들지 않는다."""
    token = idp.token("new-person", scope="booking.read", tenant="hanbit")
    Client().get("/healthz", headers=_bearer(token))
    assert not FederatedSubject.objects.exists()
