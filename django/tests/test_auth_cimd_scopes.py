"""CIMD 클라이언트의 스코프 축소(#214) — 보호 자원 메타데이터가 알린 목록을 그대로 청해도
클라이언트에게 허용된 것만 발급한다(RFC 6749 3.3). 데모 설정(`CIMD_SCOPES` ⊂ `SCOPES`) 그대로다.
"""

import urllib.parse
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import jwt
import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.models import Consent
from sandcorp_kit.auth.testing import install_test_keys, pkce_pair, recorded_cimd
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from tests.oauth import MCP, https, oauth_client, post_form, redirect_query, sign_in
from tests.people import member

if TYPE_CHECKING:
    from django.test import Client
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

DOCUMENT = Path(__file__).resolve().parents[2] / "spec/vectors/auth/cimd/claude-ai.json"
CLIENT_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "m" * 43
GRANTED = ["booking.read", "booking.update", "inquiry.read", "inquiry.reply"]
ASKED = [*GRANTED, "payments.refund"]


@pytest.fixture
def owner() -> Iterator[Membership]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        install_test_keys()
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
        with cimd.use_fetcher(recorded_cimd(DOCUMENT)):
            yield member(hanbit, "owner", "owner")


def _params(scope: str | None) -> dict[str, str]:
    _, challenge = pkce_pair(VERIFIER)
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT,
        "state": "st-1",
        "resource": MCP,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return params if scope is None else {**params, "scope": scope}


def _ask(browser: "Client", scope: str | None) -> "Response":
    return browser.get("/oauth/authorize", _params(scope))


def _allow(browser: "Client", scope: str) -> str:
    query = urllib.parse.urlencode(_params(scope))
    return redirect_query(browser.post(f"/oauth/authorize?{query}", {"decision": "allow"}))["code"]


def _token(form: dict[str, str]) -> "Response":
    base = {"client_id": CLIENT_ID, "resource": MCP}
    return post_form(https(), "/oauth/token", {**base, **form})


def _exchange(code: str) -> dict[str, str]:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    }
    response = _token(form)
    assert response.status_code == 200, response.content
    data: dict[str, str] = response.json()
    return data


def _refresh(token: str, **extra: str) -> "Response":
    return _token({"grant_type": "refresh_token", "refresh_token": token, **extra})


def _claim(access_token: str) -> str:
    claims = jwt.decode(access_token, options={"verify_signature": False})
    return str(claims["scope"])


def _narrowed() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action="auth.scope.narrowed").order_by("pk"))


def test_advertised_list_is_narrowed_to_what_the_client_may_have(owner: Membership) -> None:
    advertised = https().get("/.well-known/oauth-protected-resource/mcp").json()
    assert advertised["scopes_supported"] == ASKED
    browser = sign_in(owner.user_id)
    screen = _ask(browser, " ".join(ASKED))
    assert screen.status_code == 200, screen.content
    page = screen.content.decode()
    assert all(f"<li>{name}</li>" in page for name in GRANTED)
    assert "payments.refund</li>" not in page  # 주지 않을 것은 묻지 않는다

    tokens = _exchange(_allow(browser, " ".join(ASKED)))
    assert tokens["scope"] == " ".join(GRANTED)
    assert _claim(tokens["access_token"]) == " ".join(GRANTED)
    assert Consent.objects.get().scopes == sorted({*GRANTED, "openid"})
    (row,) = _narrowed()
    assert row.changes == {"scopes": [ASKED, GRANTED]}
    assert row.meta["client_id"] == CLIENT_ID


def test_remembered_consent_covers_the_same_request_and_narrowing_is_recorded_again(
    owner: Membership,
) -> None:
    browser = sign_in(owner.user_id)
    _allow(browser, " ".join(ASKED))
    again = _ask(browser, " ".join(ASKED))
    assert _exchange(redirect_query(again)["code"])["scope"] == " ".join(GRANTED)
    assert len(_narrowed()) == 2


def test_request_inside_the_allowed_list_is_not_recorded(owner: Membership) -> None:
    browser = sign_in(owner.user_id)
    assert _exchange(_allow(browser, "booking.read"))["scope"] == "booking.read"
    assert _narrowed() == []


def test_refresh_cannot_widen_past_the_narrowed_grant(owner: Membership) -> None:
    browser = sign_in(owner.user_id)
    tokens = _exchange(_allow(browser, " ".join(ASKED)))
    wider = _refresh(tokens["refresh_token"], scope=" ".join(ASKED))
    assert (wider.status_code, wider.json()["error"]) == (400, "invalid_scope")
    same = _refresh(tokens["refresh_token"])
    assert same.json()["scope"] == " ".join(GRANTED)


@pytest.mark.parametrize("scope", ["payments.refund", "payments.refund nope", "", None])
def test_nothing_left_is_invalid_scope(owner: Membership, scope: str | None) -> None:
    answered = redirect_query(_ask(sign_in(owner.user_id), scope))
    assert (answered["error"], answered["state"]) == ("invalid_scope", "st-1")
    assert _narrowed() == []


def test_registered_client_is_still_refused_as_a_whole(owner: Membership) -> None:
    oauth_client("mcp-app")
    params = {**_params(" ".join(ASKED)), "client_id": "mcp-app"}
    params["redirect_uri"] = "https://app.academy.test/callback"
    answered = redirect_query(sign_in(owner.user_id).get("/oauth/authorize", params))
    assert answered["error"] == "invalid_scope"
