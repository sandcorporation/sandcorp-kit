"""`spec/vectors/auth/authorization.json` 실행기 — 인가 코드·PKCE·resource 결속."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import pytest

from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import install_test_keys, pkce_pair, recorded_cimd
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.oauth import auth_settings, drop_none, https, post_form, redirect_query, sign_in
from tests.people import member
from tests.vectors import VECTORS, Case, cases, load

VECTOR = load("auth/authorization.json")
FIXTURES = VECTOR["fixtures"]
KEYS = {"authorize", "token", "repeat_token", "refresh", "reuse_refresh", "reuse_after", "settings"}

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db


def _error(response: "Response", redirect: bool) -> str | None:
    if redirect:
        return redirect_query(response).get("error")
    if response.status_code == 200:
        return None
    error: str = response.json()["error"]
    return error


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_authorization(case: Case) -> None:
    install_test_keys()
    for spec in FIXTURES["clients"]:
        OAuthClient.objects.create(created_at="2026-01-01T00:00:00Z", **spec)
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    browser = sign_in(member(hanbit, "owner", "owner").user_id)
    verifier, challenge = pkce_pair(FIXTURES["verifier"])
    expect = case["expect"]
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    settings = {"RESOURCES": FIXTURES["resources"]} | case.get("settings", {})
    document = recorded_cimd(VECTORS / FIXTURES["cimd"]["document"])
    with auth_settings(**settings), use_clock(clock), cimd.use_fetcher(document):
        params = dict(FIXTURES["authorize"], code_challenge=challenge)
        params = drop_none(params, case.get("authorize", {}))
        response = browser.get("/oauth/authorize", params)
        if response.status_code == 200:  # 제3자 클라이언트의 동의 화면
            allow = f"/oauth/authorize?{urlencode(params)}"
            response = browser.post(allow, {"decision": "allow"})
        if expect["stage"] == "authorize":
            assert response.status_code == expect["status"]
            assert _error(response, expect["redirect"]) == expect["error"]
            return
        query = redirect_query(response)
        assert query["state"] == "st-1"
        form = dict(FIXTURES["token"], code=query["code"], code_verifier=verifier)
        form = drop_none(form, case.get("token", {}))
        api = https()
        response = post_form(api, "/oauth/token", form)
        if case.get("repeat_token"):
            assert response.status_code == 200
            response = post_form(api, "/oauth/token", form)
        if expect["stage"] == "token":
            assert response.status_code == expect["status"], response.content
            assert _error(response, False) == expect["error"]
            if "scope" in expect:
                assert response.json()["scope"] == expect["scope"]
            return
        assert response.status_code == 200
        token = response.json()["refresh_token"]
        base = {
            "grant_type": "refresh_token",
            "client_id": FIXTURES["token"]["client_id"],
            "refresh_token": token,
            "resource": FIXTURES["token"]["resource"],
        }
        first = None
        if case.get("reuse_refresh"):
            first = post_form(api, "/oauth/token", base)
            assert first.status_code == 200
            clock.advance(case.get("reuse_after", 0))
        response = post_form(api, "/oauth/token", drop_none(base, case["refresh"]))
        assert response.status_code == expect["status"], response.content
        assert _error(response, False) == expect["error"]
        if expect.get("same_successor"):
            assert first is not None
            assert response.json()["refresh_token"] == first.json()["refresh_token"]
        if "successor_after" in expect:
            assert first is not None
            follow = dict(base, refresh_token=first.json()["refresh_token"])
            after = post_form(api, "/oauth/token", follow)
            want = expect["successor_after"]
            assert (after.status_code, _error(after, False)) == (
                (200, None) if want == "ok" else (400, want)
            )
