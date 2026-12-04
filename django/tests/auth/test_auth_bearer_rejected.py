"""`AUTH["ON_BEARER_REJECTED"]` — Bearer 401 의 사유를 앱이 받는 훅(#142).

입구마다 같은 훅에 닿는다: HTTP `BearerMiddleware`, MCP 엔드포인트(동기·async), `PROTECTED_PATHS`
경계. 응답은 훅이 있든 없든 같고, 훅이 던져도 같다.
"""

import copy
import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.checks import run_checks
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import BEARER_REJECTION_REASONS
from sandcorp_kit.auth.testing import FakeIssuer, install_test_keys
from sandcorp_kit.auth.tokens import AccessToken
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from tests.bearer_hook import BOOM, HOOK, seen
from tests.mcp_helpers import ENTRY_PATH, app_mcp, rpc, send
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = ISS + "/.well-known/jwks.json"
API = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"
BOOKINGS = "/api/bookings"


@pytest.fixture(autouse=True)
def calls() -> Iterator[list[tuple[str, str]]]:
    seen.clear()
    yield seen
    seen.clear()


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    issuer = FakeIssuer(ISS, JWKS, audience=API, tenant_claim="academy")
    clear_jwks_caches()
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))), use_network(issuer.network):
        yield issuer
    clear_jwks_caches()


@pytest.fixture
def teacher() -> Membership:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    membership = member(hanbit, "teacher", "staff")
    FederatedSubject.objects.create(
        iss=ISS, sub="idp-teacher", user=membership.user, created_at=now()
    )
    return membership


def _kit(**auth: object) -> dict[str, object]:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"]).update(auth)
    return kit


def _hooked(hook: str = HOOK, **auth: object) -> "override_settings":
    return override_settings(SANDCORP_KIT=_kit(ON_BEARER_REJECTED=hook, **auth))


def _get(token: str, path: str = BOOKINGS) -> "Response":
    return Client().get(path, headers={"Authorization": f"Bearer {token}"})


def _tamper(token: str) -> str:
    head, payload, signature = token.split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    return ".".join((head, payload, flipped))


def _token(idp: FakeIssuer, **overrides: object) -> str:
    return idp.token("idp-teacher", scope="booking.read", tenant="hanbit", **overrides)  # type: ignore[arg-type]


# --- HTTP Bearer 미들웨어 입구 ---


def test_without_the_hook_the_answer_is_unchanged(idp: FakeIssuer, teacher: Membership) -> None:
    response = _get(_token(idp, lifetime=-31))
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert "WWW-Authenticate" in response
    assert seen == []


@pytest.mark.parametrize(
    "reason",
    [
        "expired",
        "malformed",
        "untrusted_issuer",
        "signature",
        "typ",
        "claims",
        "not_yet_valid",
        "audience",
        "unmapped_subject",
        "inactive_user",
        "unknown_client",
    ],
)
def test_every_rejection_reason_reaches_the_hook_once(
    reason: str, idp: FakeIssuer, teacher: Membership
) -> None:
    future = int((datetime(2026, 3, 1, 9, 0, tzinfo=UTC) + timedelta(hours=1)).timestamp())
    tokens: dict[str, Callable[[], str]] = {
        "expired": lambda: _token(idp, lifetime=-31),
        "malformed": lambda: "not-a-jwt",
        "untrusted_issuer": lambda: _token(idp, iss="https://rogue.test"),
        "signature": lambda: _tamper(_token(idp)),
        "typ": lambda: _token(idp, typ="JWT"),
        "claims": lambda: _token(idp, jti=None),
        "not_yet_valid": lambda: _token(idp, nbf=future),
        "audience": lambda: _token(idp, aud="https://other.test/api"),
        "unmapped_subject": lambda: idp.token("stranger", tenant="hanbit"),
        "inactive_user": lambda: _token(idp),
        "unknown_client": lambda: idp.token("batch-1", client_id="batch-1", tenant="hanbit"),
    }
    if reason == "inactive_user":
        User.objects.filter(pk=teacher.user.pk).update(is_active=False)
    with _hooked():
        response = _get(tokens[reason]())
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert seen == [(BOOKINGS, reason)]
    assert reason in BEARER_REJECTION_REASONS


def test_success_and_no_bearer_never_call_the_hook(idp: FakeIssuer, teacher: Membership) -> None:
    with _hooked():
        assert _get(_token(idp)).status_code == 200
        assert Client().get(BOOKINGS).status_code in (401, 403)
    assert seen == []


def test_the_answer_is_the_same_with_the_hook_and_when_the_hook_raises(
    idp: FakeIssuer, teacher: Membership, caplog: pytest.LogCaptureFixture
) -> None:
    token = _token(idp, lifetime=-31)

    def shape(response: "Response") -> tuple[int, dict[str, object], str]:
        return (response.status_code, response.json(), response["WWW-Authenticate"])

    plain = shape(_get(token))
    with _hooked():
        assert shape(_get(token)) == plain
    with _hooked(BOOM), caplog.at_level(logging.WARNING, logger="sandcorp_kit.auth"):
        assert shape(_get(token)) == plain
    assert seen[-1] == (BOOKINGS, "expired")
    assert "ON_BEARER_REJECTED" in caplog.text and "RuntimeError" in caplog.text
    assert "secret-token-value" not in caplog.text  # 예외 문장은 안 남긴다


def test_unresolvable_hook_path_does_not_change_the_answer(
    idp: FakeIssuer, teacher: Membership, caplog: pytest.LogCaptureFixture
) -> None:
    with _hooked("tests.bearer_hook.nope"), caplog.at_level(logging.WARNING):
        response = _get(_token(idp, lifetime=-31))
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert "ON_BEARER_REJECTED" in caplog.text


def test_system_check_flags_an_unresolvable_hook_path() -> None:
    with _hooked("tests.bearer_hook.nope"):
        assert "kit_auth.E005" in {m.id for m in run_checks()}
    with _hooked():
        assert "kit_auth.E005" not in {m.id for m in run_checks()}


# --- MCP 입구(동기·async) ---


def test_mcp_entries_reach_the_same_hook(
    mcp_entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    path = ENTRY_PATH[mcp_entry]
    expired = idp.token("idp-teacher", scope="booking.read", aud=MCP, lifetime=-31)
    with _hooked():
        by_token = send(mcp_entry, rpc("ping"), token=expired)
        no_token = send(mcp_entry, rpc("ping"))
    assert (by_token.status_code, by_token.json()["error"]) == (401, "invalid_token")
    assert no_token.status_code == 401
    assert seen == [(path, "expired"), (path, "missing")]


def test_mcp_answers_are_the_same_with_and_without_the_hook(
    mcp_entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    expired = idp.token("idp-teacher", scope="booking.read", aud=MCP, lifetime=-31)

    def shape(response: "Response") -> tuple[int, bytes, str]:
        return (response.status_code, response.content, response["WWW-Authenticate"])

    plain = [shape(send(mcp_entry, rpc("ping"), token=t)) for t in (expired, None)]
    with _hooked(BOOM):
        hooked = [shape(send(mcp_entry, rpc("ping"), token=t)) for t in (expired, None)]
    assert hooked == plain
    assert len(seen) == 2


def test_bearer_outside_protected_paths_reaches_the_hook_at_the_mcp_door(
    mcp_entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    """`PROTECTED_PATHS` 밖 Bearer 는 읽히지 않는다 — MCP 는 토큰이 없는 것으로 401 하고 훅은
    그 까닭(경계 밖)을 받는다. 보호 경로 안의 HTTP 입구는 그대로 사유를 받는다."""
    path = ENTRY_PATH[mcp_entry]
    token = idp.token("idp-teacher", scope="booking.read", aud=MCP)
    with _hooked(PROTECTED_PATHS=["/api"]):
        response = send(mcp_entry, rpc("ping"), token=token)
        api = _get(_token(idp, lifetime=-31))
    assert response.status_code == 401 and api.status_code == 401
    assert seen == [(path, "outside_protected_paths"), (BOOKINGS, "expired")]


def test_mcp_without_the_bearer_middleware_reports_unverified(
    mcp_entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    token = idp.token("idp-teacher", scope="booking.read", aud=MCP)
    middleware = [m for m in settings.MIDDLEWARE if not m.endswith("BearerMiddleware")]
    with _hooked(), override_settings(MIDDLEWARE=middleware):
        response = send(mcp_entry, rpc("ping"), token=token)
    assert response.status_code == 401
    assert seen == [(ENTRY_PATH[mcp_entry], "unverified")]


def test_mcp_resource_mismatch_reports_audience(
    mcp_entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    """미들웨어는 `RESOURCES` 의 `aud` 로 통과시켰지만 이 MCP 서버의 `RESOURCE` 가 다르다."""
    from tests.mcp_helpers import base_mcp, mcp_settings

    token = idp.token("idp-teacher", scope="booking.read", aud=MCP)
    other = {**base_mcp(), "RESOURCE": "https://api.academy.test/other"}
    with _hooked(), mcp_settings(other, [MCP]):  # 뒤 설정이 앞 설정(훅) 위에 얹힌다
        response = send(mcp_entry, rpc("ping"), token=token)
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert seen == [(ENTRY_PATH[mcp_entry], "audience")]


def test_app_principal_resolver_owns_authentication_so_the_hook_stays_quiet(
    mcp_entry: str, teacher: Membership
) -> None:
    with _hooked(), app_mcp():
        response = send(mcp_entry, rpc("ping"), **{"X-Tenant": "hanbit"})
    assert response.status_code == 401  # 해석기(앱)의 401 — Bearer 거절이 아니다
    assert seen == []


# --- 키트 인가 서버의 회수(`revoked`)와 목록 밖 사유(`other`) ---


@pytest.fixture
def kit_grant(idp: FakeIssuer, teacher: Membership) -> Iterator[tuple[str, str]]:
    """키트가 발급한 토큰 둘(API 용·MCP 용) — 발급 뒤 회수할 수 있다."""
    from tests.mcp_helpers import kit_token
    from tests.oauth import oauth_client

    install_test_keys()
    app = oauth_client("claude", scopes=("booking.read", "thing.read"))
    hanbit = Tenant.objects.get(slug="hanbit")
    yield (
        kit_token(teacher.user, app, hanbit, scope="booking.read", resource=API),
        kit_token(teacher.user, app, hanbit, scope="booking.read", resource=MCP),
    )


def test_revoked_grant_reaches_the_hook_on_http_and_both_mcp_entries(
    mcp_entry: str, kit_grant: tuple[str, str], teacher: Membership
) -> None:
    from sandcorp_kit.auth.issuer import revoke_grants
    from tests.oauth import https

    api, mcp = kit_grant
    revoke_grants(reason="user_inactive", user_id=teacher.user.pk)
    with _hooked():
        http = https(Authorization=f"Bearer {api}", **{"X-Tenant": "hanbit"}).get(BOOKINGS)
        by_mcp = send(mcp_entry, rpc("ping"), token=mcp)
    assert (http.status_code, by_mcp.status_code) == (401, 401)
    assert seen == [(BOOKINGS, "revoked"), (ENTRY_PATH[mcp_entry], "revoked")]


def test_reason_outside_the_closed_list_is_reported_as_other(
    mcp_entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    """공개 `register_check` 가 목록 밖 사유로 거부하면 훅은 `other` 를 받는다.
    보안 기록에는 원래 사유가 남는다."""
    from sandcorp_kit.auth import tokens

    def deny_all(access: AccessToken) -> None:
        raise tokens.TokenRejected("app_policy")

    tokens.register_check(deny_all)
    try:
        with _hooked():
            http = _get(_token(idp))
            by_mcp = send(
                mcp_entry,
                rpc("ping"),
                token=idp.token("idp-teacher", scope="booking.read", aud=MCP),
            )
    finally:
        tokens._checks.remove(deny_all)
    assert (http.status_code, by_mcp.status_code) == (401, 401)
    assert seen == [(BOOKINGS, "other"), (ENTRY_PATH[mcp_entry], "other")]
    assert AuditEvent.objects.filter(
        action="auth.token.rejected", meta__reason="app_policy"
    ).exists()
