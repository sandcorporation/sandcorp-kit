"""보호 자원 인가(#210) — PRM `scopes_supported`·401 `scope=`·403 챌린지의 바깥 이름·
사람(federated) 토큰의 요청별 검사 `ALLOW_FEDERATED_USER`·PRM 경로의 뒤 슬래시.
"""

import copy
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient, FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import trusted_issuers
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role
from tests.federated_allow import ALLOW, gate
from tests.mcp import kit_token, rpc, send
from tests.oauth import oauth_client
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
HOST = "https://api.academy.test"
API = HOST + "/api"
MCP = HOST + "/mcp"
BOOKINGS = "/api/bookings"
PRM = "/.well-known/oauth-protected-resource"
EXTERNAL = ["design:read", "design:write"]
LOCAL = ["booking.read", "booking.update", "inquiry.read", "inquiry.reply", "payments.refund"]


def _kit(
    *,
    issuer: Mapping[str, object] | None = None,
    **auth: object,
) -> override_settings:
    """데모 설정에 외부 issuer 항목(`issuer`)과 `AUTH` 값(`auth`)을 덮는다."""
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    section = cast(dict[str, object], kit["AUTH"])
    issuers = cast(list[dict[str, object]], section["TRUSTED_ISSUERS"])
    issuers[0].update(issuer or {})
    section.update(auth)
    return override_settings(SANDCORP_KIT=kit)


def _external_only(issuer: Mapping[str, object] | None = None, **auth: object) -> override_settings:
    return _kit(issuer=issuer, MODES=["resource_server"], **auth)


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    gate.reset()
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        issuer = FakeIssuer(ISS, JWKS, audience=API, tenant_claim="academy")
        clear_jwks_caches()
        with use_network(issuer.network):
            yield issuer
        clear_jwks_caches()


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def teacher(hanbit: Tenant) -> Membership:
    membership = member(hanbit, "teacher", "staff")
    FederatedSubject.objects.create(
        iss=ISS, sub="idp-teacher", user=membership.user, created_at=datetime.now(UTC)
    )
    return membership


def _get(token: str) -> "Response":
    headers = {"Authorization": f"Bearer {token}", "X-Tenant": "hanbit"}
    return Client().get(BOOKINGS, headers=headers)


def _token(idp: FakeIssuer, *, aud: str = API, scope: str = "booking.read", **extra: Any) -> str:
    return idp.token("idp-teacher", aud=aud, scope=scope, **extra)


def _prm(path: str = "") -> dict[str, object]:
    response = Client().get(PRM + path)
    assert response.status_code == 200, (path, response.content)
    return cast(dict[str, object], response.json())


def _challenge(scopes: Sequence[str] | None, path: str, error: str | None = None) -> str:
    fields = [f'error="{error}"'] if error else []
    if scopes:
        fields.append(f'scope="{" ".join(scopes)}"')
    fields.append(f'resource_metadata="{HOST}{PRM}{path}"')
    return "Bearer " + ", ".join(fields)


# ── PRM `scopes_supported` ──────────────────────────────────────────────────────


def test_external_resource_without_config_has_no_scopes_field() -> None:
    with _external_only():
        assert "scopes_supported" not in _prm("/api")


def test_external_resource_lists_configured_outside_names() -> None:
    scope_map = {"design:read": "booking.read", "design:write": "booking.update"}
    with _external_only({"scopes_supported": EXTERNAL, "scope_map": scope_map}):
        assert _prm("/api")["scopes_supported"] == EXTERNAL  # 바깥 이름 그대로


def test_local_resource_lists_the_scopes_setting() -> None:
    assert _prm("/mcp")["scopes_supported"] == sorted(LOCAL)


def test_shared_resource_lists_the_union() -> None:
    with _kit(issuer={"scopes_supported": EXTERNAL}):
        assert _prm("/api")["scopes_supported"] == sorted({*LOCAL, *EXTERNAL})


def test_local_resource_without_scopes_has_no_field() -> None:
    with _kit(SCOPES=[]):
        assert "scopes_supported" not in _prm("/mcp")


def test_unusable_local_scope_names_are_left_out() -> None:
    with _kit(SCOPES=["booking.read", 'bad"name', "two words"]):
        assert _prm("/mcp")["scopes_supported"] == ["booking.read"]


@pytest.mark.parametrize("path", ["/api", "/mcp"])
def test_trailing_slash_gives_the_same_metadata(path: str) -> None:
    assert _prm(path + "/") == _prm(path)


def test_trailing_slash_on_the_root_resource() -> None:
    with _external_only({"audience": HOST, "scopes_supported": EXTERNAL}):
        assert _prm("/") == _prm("")


# ── 401 `scope=` ───────────────────────────────────────────────────────────────


def test_rest_401_carries_the_configured_scopes(idp: FakeIssuer) -> None:
    with _external_only({"scopes_supported": EXTERNAL}):
        response = _get(_token(idp, lifetime=-31))
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == _challenge(EXTERNAL, "/api", "invalid_token")


def test_mcp_401_carries_the_resource_scopes(mcp_entry: str, idp: FakeIssuer) -> None:
    anonymous = send(mcp_entry, rpc("ping"))
    expired = send(mcp_entry, rpc("ping"), token=_token(idp, aud=MCP, lifetime=-31))
    assert anonymous["WWW-Authenticate"] == _challenge(sorted(LOCAL), "/mcp")
    assert expired["WWW-Authenticate"] == _challenge(sorted(LOCAL), "/mcp", "invalid_token")


def test_401_without_config_is_unchanged(mcp_entry: str, idp: FakeIssuer) -> None:
    with _external_only():
        rest = _get(_token(idp, lifetime=-31))
        mcp = send(mcp_entry, rpc("ping"))
    assert rest["WWW-Authenticate"] == _challenge(None, "/api", "invalid_token")
    assert mcp["WWW-Authenticate"] == _challenge(None, "/mcp")


@pytest.mark.parametrize(
    "bad",
    ["design:read", ["two words"], ['quo"te'], ["back\\slash"], [""], ["한글"], [3], ["a\r\nb"]],
)
def test_bad_scopes_supported_is_refused(bad: object) -> None:
    with _external_only({"scopes_supported": bad}):
        assert "kit_auth.E011" in {m.id for m in run_checks()}
        with pytest.raises(ImproperlyConfigured):
            trusted_issuers()


def test_good_scopes_supported_passes_the_check() -> None:
    with _external_only({"scopes_supported": [*EXTERNAL, "https://example.test/read"]}):
        assert "kit_auth.E011" not in {m.id for m in run_checks()}


# ── 403 `insufficient_scope` 챌린지의 이름 ─────────────────────────────────────

_READ = {"design:read": "booking.read"}


@pytest.mark.parametrize(
    ("issuer", "named"),
    [
        pytest.param({}, "inquiry.reply", id="no-map-same-name"),
        pytest.param(
            {"scope_map": {**_READ, "design:write": ["booking.read", "inquiry.reply"]}},
            "design:write",
            id="mapped-back",
        ),
        pytest.param(
            {"scope_map": {**_READ, "admin": "*", "design:write": "inquiry.reply"}},
            "design:write",
            id="narrowest",
        ),
        pytest.param(
            {"scope_map": {**_READ, "a": "inquiry.reply", "b": "inquiry.reply"}},
            None,
            id="ambiguous",
        ),
        pytest.param({"scope_map": _READ}, None, id="nothing-covers"),
        pytest.param(
            {
                "scope_map": {**_READ, "design:write": "inquiry.reply", "old": "inquiry.reply"},
                "scopes_supported": EXTERNAL,
            },
            "design:write",
            id="advertised-only",
        ),
        pytest.param(
            {"scope_map": _READ, "scopes_supported": ["design:read", "inquiry.reply"]},
            "inquiry.reply",
            id="advertised-unmapped",
        ),
        pytest.param({"scopes_supported": EXTERNAL}, None, id="advertised-without-it"),
    ],
)
def test_403_challenge_uses_outside_names(
    mcp_entry: str,
    idp: FakeIssuer,
    teacher: Membership,
    issuer: Mapping[str, object],
    named: str | None,
) -> None:
    call = rpc("tools/call", {"name": "reply_inquiry", "arguments": {"inquiry": 1, "body": "x"}})
    with _kit(issuer=issuer):
        token = _token(idp, aud=MCP, scope="design:read")
        refused = send(mcp_entry, call, token=token, **{"X-Tenant": "hanbit"})
    assert refused.status_code == 403
    scopes = None if named is None else [named]
    assert refused["WWW-Authenticate"] == _challenge(scopes, "/mcp", "insufficient_scope")


def test_403_challenge_for_a_kit_token_keeps_the_kit_name(
    mcp_entry: str, teacher: Membership, hanbit: Tenant
) -> None:
    token = kit_token(
        teacher.user, oauth_client("mcp-app"), hanbit, scope="booking.read", resource=MCP
    )
    call = rpc("tools/call", {"name": "reply_inquiry", "arguments": {"inquiry": 1, "body": "x"}})
    refused = send(mcp_entry, call, token=token)
    assert refused["WWW-Authenticate"] == _challenge(
        ["inquiry.reply"], "/mcp", "insufficient_scope"
    )


# ── 사람 토큰의 요청별 검사 `ALLOW_FEDERATED_USER` ─────────────────────────────


def _call_entry(entry: str, idp: FakeIssuer) -> "Response":
    """`api` 는 REST, `sync`·`async` 는 MCP 입구."""
    if entry == "api":
        return _get(_token(idp))
    return send(entry, rpc("ping"), token=_token(idp, aud=MCP), **{"X-Tenant": "hanbit"})


ENTRANCES = ("api", "sync", "async")


@pytest.mark.parametrize("entry", ENTRANCES)
def test_allowed_user_is_asked_on_every_request(
    entry: str, idp: FakeIssuer, teacher: Membership
) -> None:
    with _kit(ALLOW_FEDERATED_USER=ALLOW):
        assert [_call_entry(entry, idp).status_code for _ in range(2)] == [200, 200]
    assert gate.seen == ["idp-teacher", "idp-teacher"]


@pytest.mark.parametrize(
    "answer",
    [False, None, 1, "yes", RuntimeError("비밀이 섞였을 문장")],
    ids=["false", "none", "one", "string", "raises"],
)
@pytest.mark.parametrize("entry", ENTRANCES)
def test_refused_user_gets_403(
    entry: str,
    answer: object,
    idp: FakeIssuer,
    teacher: Membership,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate.answer = answer
    with _kit(ALLOW_FEDERATED_USER=ALLOW):
        response = _call_entry(entry, idp)
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    assert "WWW-Authenticate" not in response
    records = AuditEvent.objects.filter(action="auth.federated.refused", meta__reason="not_allowed")
    assert records.count() == 1
    assert "비밀이" not in caplog.text and "비밀이" not in response.content.decode()


@pytest.mark.parametrize("entry", ENTRANCES)
def test_without_the_hook_nothing_changes(entry: str, idp: FakeIssuer, teacher: Membership) -> None:
    gate.answer = False
    assert _call_entry(entry, idp).status_code == 200
    assert gate.seen == []


def test_unloadable_hook_closes_and_fails_the_check(idp: FakeIssuer, teacher: Membership) -> None:
    with _kit(ALLOW_FEDERATED_USER="tests.federated_allow.missing"):
        assert "kit_auth.E012" in {m.id for m in run_checks()}
        assert _get(_token(idp)).status_code == 403
    with _kit(ALLOW_FEDERATED_USER=ALLOW):
        assert "kit_auth.E012" not in {m.id for m in run_checks()}


def test_refused_newcomer_is_not_linked(idp: FakeIssuer, hanbit: Tenant) -> None:
    """거부는 가입 정책보다 먼저다 — 사용자·연결 행이 생기지 않는다."""
    gate.answer = False
    first = "tests.test_auth_resource.make_user"
    with _kit(ALLOW_FEDERATED_USER=ALLOW, ON_FIRST_FEDERATED_LOGIN=first):
        response = _get(idp.token("new-1", scope="booking.read", tenant="hanbit"))
    assert response.status_code == 403
    assert not FederatedSubject.objects.exists() and not User.objects.exists()


def test_invalid_token_stays_401_without_asking(idp: FakeIssuer, teacher: Membership) -> None:
    gate.answer = False
    with _kit(ALLOW_FEDERATED_USER=ALLOW):
        assert _get(_token(idp, lifetime=-31)).status_code == 401
    assert gate.seen == []


def test_machine_and_kit_tokens_are_not_asked(
    idp: FakeIssuer, teacher: Membership, hanbit: Tenant
) -> None:
    client = FederatedClient.objects.create(iss=ISS, client_id="report-bot", name="보고서 봇")
    ClientRoleAssignment.objects.create(
        client=client,
        tenant=hanbit,
        role=Role.objects.get(key="viewer", tenant__isnull=True),
        granted_at=datetime.now(UTC),
    )
    machine = idp.token(
        "client:report-bot", client_id="report-bot", scope="booking.read", tenant="hanbit"
    )
    own = kit_token(
        teacher.user, oauth_client("api-app"), hanbit, scope="booking.read", resource=API
    )
    gate.answer = False
    with _kit(ALLOW_FEDERATED_USER=ALLOW):
        assert _get(machine).status_code == 200
        assert _get(own).status_code == 200
    assert gate.seen == []
