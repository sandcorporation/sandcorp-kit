"""CIMD 클라이언트의 스코프 축소(#214) — 보호 자원 메타데이터가 알린 목록을 그대로 청해도
클라이언트에게 허용된 것만 발급한다(RFC 6749 3.3). 데모 설정(`CIMD_SCOPES` ⊂ `SCOPES`) 그대로다.
"""

import copy
import urllib.parse
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import jwt
import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.models import Consent, OAuthClient
from sandcorp_kit.auth.testing import install_test_keys, pkce_pair, recorded_cimd
from sandcorp_kit.core import state
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from tests.oauth import (
    MCP,
    https,
    issue,
    oauth_client,
    post_form,
    redirect_query,
    refresh,
    sign_in,
)
from tests.people import member
from tests.state_backends import REFRESH_BACKENDS, redis_url, skip_reason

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


# ── `CIMD_SCOPES` 의 꼴(#221) ────────────────────────────────────────────────


def _cimd_conf(**auth: object) -> override_settings:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"]).update(auth)
    return override_settings(SANDCORP_KIT=kit)


# 문자열은 글자 목록으로 펼치면 `*` 가 생기고, Mapping 은 키 목록이 된다.
BAD_SHAPES = ["booking.*", "*", {"*": "x"}, None, 7]


@pytest.mark.parametrize("bad", [*BAD_SHAPES, ["booking"], ["booking.read", 3], ["a b.c"]])
def test_bad_cimd_scopes_fail_the_check(bad: object) -> None:
    with _cimd_conf(CIMD_SCOPES=bad):
        assert [m.id for m in run_checks() if m.id == "kit_auth.E014"] == ["kit_auth.E014"]


@pytest.mark.parametrize("good", [[], ("booking.read",), ["booking.*", "*"], ["openid", "a.b"]])
def test_good_cimd_scopes_pass_the_check(good: object) -> None:
    with _cimd_conf(CIMD_SCOPES=good):
        assert [m.id for m in run_checks() if m.id == "kit_auth.E014"] == []


@pytest.mark.parametrize("bad", BAD_SHAPES)
@pytest.mark.parametrize("asked", ["*", "booking.read"])
def test_cimd_scopes_that_are_not_a_list_allow_nothing(
    owner: Membership, bad: object, asked: str
) -> None:
    with _cimd_conf(CIMD_SCOPES=bad):
        answered = redirect_query(_ask(sign_in(owner.user_id), asked))
    assert answered["error"] == "invalid_scope"
    assert OAuthClient.objects.get().allowed_scopes == []


def test_bad_elements_are_dropped_at_runtime(owner: Membership) -> None:
    with _cimd_conf(CIMD_SCOPES=["booking.read", "booking", 3]):
        browser = sign_in(owner.user_id)
        assert redirect_query(_ask(browser, "booking"))["error"] == "invalid_scope"
        assert OAuthClient.objects.get().allowed_scopes == ["booking.read"]


def test_cached_row_follows_the_current_setting(owner: Membership) -> None:
    """고치기 전에 만든 행(글자 목록)이 문서 캐시 동안 남지 않는다."""
    browser = sign_in(owner.user_id)
    assert _ask(browser, "booking.read").status_code == 200
    OAuthClient.objects.update(
        allowed_scopes=list("booking.*"), metadata_expires_at=datetime(2026, 3, 2, tzinfo=UTC)
    )
    assert redirect_query(_ask(browser, "*"))["error"] == "invalid_scope"
    assert OAuthClient.objects.get().allowed_scopes == GRANTED


# ── SCOPES 가 빈 앱의 CIMD(#221) ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("auth", "warned"),
    [
        ({"SCOPES": []}, True),
        ({"SCOPES": ()}, True),
        ({}, False),
        ({"SCOPES": [], "CIMD": False}, False),
        ({"SCOPES": [], "MODES": ["session"]}, False),
    ],
)
def test_cimd_without_scopes_warns(auth: dict[str, object], warned: bool) -> None:
    with _cimd_conf(**auth):
        found = [m.id for m in run_checks() if m.id == "kit_auth.W008"]
    assert found == (["kit_auth.W008"] if warned else [])


def test_without_scopes_a_request_without_scope_is_still_refused(owner: Membership) -> None:
    with _cimd_conf(SCOPES=[]):
        answered = redirect_query(_ask(sign_in(owner.user_id), None))
    assert answered["error"] == "invalid_scope"


# ── 갱신 때의 스코프(#221) ───────────────────────────────────────────────────


@pytest.fixture(params=REFRESH_BACKENDS)
def backend(request: pytest.FixtureRequest) -> Iterator[str]:
    name = str(request.param)
    reason = skip_reason(name)
    if reason is not None:
        pytest.skip(reason)
    state.reset()
    with override_settings(
        KIT_STATE_BACKEND=name,
        KIT_STATE_REDIS_URL=redis_url(),
        KIT_STATE_REDIS_PREFIX=f"t{uuid.uuid4().hex[:8]}",
    ):
        yield name
        flush = getattr(state.refresh_store(), "flush", None)
        if flush is not None:
            flush()
    state.reset()


def _error(response: "Response") -> tuple[int, str]:
    return response.status_code, response.json()["error"]


@pytest.mark.usefixtures("backend")
def test_refresh_does_not_reissue_a_scope_the_setting_no_longer_allows(owner: Membership) -> None:
    with _cimd_conf(CIMD_SCOPES=["*"]):
        tokens = _exchange(_allow(sign_in(owner.user_id), "*"))
    assert tokens["scope"] == "*"
    with _cimd_conf(CIMD_SCOPES=["booking.read"]):
        assert _error(_refresh(tokens["refresh_token"])) == (400, "invalid_grant")


@pytest.mark.usefixtures("backend")
def test_refresh_narrows_the_grant_and_it_stays_narrowed(owner: Membership) -> None:
    tokens = _exchange(_allow(sign_in(owner.user_id), " ".join(GRANTED)))
    with _cimd_conf(CIMD_SCOPES=["booking.read"]):
        narrowed = _refresh(tokens["refresh_token"]).json()
    assert narrowed["scope"] == _claim(narrowed["access_token"]) == "booking.read"
    (row,) = _narrowed()
    assert row.changes == {"scopes": [GRANTED, ["booking.read"]]}

    # 설정을 다시 넓혀도 줄인 grant 는 넓어지지 않는다
    wider = _refresh(narrowed["refresh_token"], scope="booking.update")
    assert _error(wider) == (400, "invalid_scope")
    again = _refresh(narrowed["refresh_token"]).json()
    assert again["scope"] == _claim(again["access_token"]) == "booking.read"
    assert len(_narrowed()) == 1


@pytest.mark.usefixtures("backend")
def test_asking_only_for_a_removed_scope_is_invalid_grant(owner: Membership) -> None:
    tokens = _exchange(_allow(sign_in(owner.user_id), " ".join(GRANTED)))
    with _cimd_conf(CIMD_SCOPES=["booking.read"]):
        refused = _refresh(tokens["refresh_token"], scope="booking.update")
        assert _error(refused) == (400, "invalid_grant")
        # 거부는 회전보다 앞이다 — 같은 토큰이 남은 스코프로 통한다
        assert _refresh(tokens["refresh_token"]).json()["scope"] == "booking.read"


def test_asking_for_a_subset_does_not_shrink_the_grant(owner: Membership) -> None:
    tokens = _exchange(_allow(sign_in(owner.user_id), " ".join(GRANTED)))
    part = _refresh(tokens["refresh_token"], scope="booking.read").json()
    assert part["scope"] == "booking.read"
    assert _refresh(part["refresh_token"]).json()["scope"] == " ".join(GRANTED)
    assert _narrowed() == []


@pytest.mark.usefixtures("backend")
def test_registered_client_refresh_follows_its_allowed_scopes(owner: Membership) -> None:
    app = oauth_client()
    tokens = issue(sign_in(owner.user_id), scope="booking.read booking.update")

    def allow(*scopes: str) -> None:
        OAuthClient.objects.filter(pk=app.pk).update(allowed_scopes=list(scopes))

    allow("booking.read")
    narrowed = refresh(https(), tokens["refresh_token"]).json()
    assert narrowed["scope"] == _claim(narrowed["access_token"]) == "booking.read"
    assert [row.meta["client_id"] for row in _narrowed()] == [app.client_id]
    allow("booking.read", "booking.update")
    again = refresh(https(), narrowed["refresh_token"]).json()
    assert again["scope"] == "booking.read"
    allow()
    assert _error(refresh(https(), again["refresh_token"])) == (400, "invalid_grant")


def test_allow_scope_on_a_cimd_row_is_refused(owner: Membership) -> None:
    assert _ask(sign_in(owner.user_id), "booking.read").status_code == 200
    with pytest.raises(CommandError, match="CIMD_SCOPES"):
        call_command("kit_clients", "allow-scope", CLIENT_ID, "payments.refund")
    assert OAuthClient.objects.get().allowed_scopes == GRANTED
