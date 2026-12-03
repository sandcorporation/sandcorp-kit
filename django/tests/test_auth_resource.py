"""`kit_auth` 자원 서버 — Bearer 미들웨어·연합 주체·클라이언트 배정·보호 자원 메타데이터."""

import copy
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient, FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import metadata_url
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import AccessToken, TrustedIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
BOOKINGS = "/api/bookings"


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def idp(clock: FixedClock) -> Iterator[FakeIssuer]:
    issuer = FakeIssuer(ISS, JWKS, audience=AUD, tenant_claim="academy")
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


def _demo_scopes() -> list[str]:
    auth = cast(dict[str, object], settings.SANDCORP_KIT["AUTH"])
    return sorted(cast(list[str], auth["SCOPES"]))


def _get(token: str, path: str = BOOKINGS, **headers: str) -> "Response":
    return Client().get(path, headers={"Authorization": f"Bearer {token}", **headers})


def _rejected(reason: str) -> bool:
    return AuditEvent.objects.filter(action="auth.token.rejected", meta__reason=reason).exists()


def test_delegated_scopes_are_token_and_role(idp: FakeIssuer, teacher: Membership) -> None:
    client = Client()
    bearer = idp.token("idp-teacher", scope="booking.read booking.delete", tenant="hanbit")
    response = client.get(BOOKINGS, headers={"Authorization": f"Bearer {bearer}"})
    assert response.status_code == 200
    # 토큰에 booking.read 가 없으면 역할이 있어도 못 본다.
    narrow = idp.token("idp-teacher", scope="audit.read", tenant="hanbit")
    response = client.get(BOOKINGS, headers={"Authorization": f"Bearer {narrow}"})
    assert (response.status_code, response.json()["error"]) == (403, "insufficient_scope")


def test_rejection_answers_www_authenticate(idp: FakeIssuer, teacher: Membership) -> None:
    expired = idp.token("idp-teacher", scope="booking.read", tenant="hanbit", lifetime=-31)
    response = Client().get(BOOKINGS, headers={"Authorization": f"Bearer {expired}"})
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert response["WWW-Authenticate"] == (
        'Bearer error="invalid_token", '
        f'scope="{" ".join(_demo_scopes())}", '
        'resource_metadata="https://api.academy.test/.well-known/oauth-protected-resource/api"'
    )
    assert _rejected("expired")
    wrong_aud = idp.token("idp-teacher", tenant="hanbit", aud="https://other.test/api")
    assert Client().get(BOOKINGS, headers={"Authorization": f"Bearer {wrong_aud}"}).status_code
    assert _rejected("audience")


def test_same_sub_from_other_issuer_is_not_the_same_user(
    idp: FakeIssuer, teacher: Membership
) -> None:
    other = FakeIssuer("https://idp.other.test", "https://idp.other.test/jwks", audience=AUD)
    settings = {
        "AUTH": {
            "MODES": ["resource_server"],
            "TRUSTED_ISSUERS": [
                {"iss": ISS, "jwks_uri": JWKS, "audience": AUD, "tenant_claim": "academy"},
                {"iss": other.iss, "jwks_uri": other.jwks_uri, "audience": AUD},
            ],
        }
    }
    with override_settings(SANDCORP_KIT=settings), use_network(other.network):
        token = other.token("idp-teacher", scope="booking.read", tenant="hanbit")
        response = Client().get(BOOKINGS, headers={"Authorization": f"Bearer {token}"})
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert _rejected("unmapped_subject")


def test_untrusted_issuer_never_fetches_its_keys(clock: FixedClock, hanbit: Tenant) -> None:
    rogue = FakeIssuer("https://rogue.test", "https://rogue.test/jwks", audience=AUD)
    with use_network(rogue.network):
        token = rogue.token("x", scope="booking.read", tenant="hanbit")
        response = Client().get(BOOKINGS, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401 and not rogue.net.resolved and not rogue.net.calls
    assert _rejected("untrusted_issuer")


def make_user(access: AccessToken) -> User | None:
    if access.sub.startswith("blocked-"):
        return None
    user = User.objects.create_user(f"fed-{access.sub}")
    Membership.objects.create(tenant=Tenant.objects.get(slug="hanbit"), user=user)
    return user


def test_first_federated_login_hook(idp: FakeIssuer, hanbit: Tenant) -> None:
    hooked = {
        "AUTH": {
            "MODES": ["resource_server"],
            "TRUSTED_ISSUERS": [
                {"iss": ISS, "jwks_uri": JWKS, "audience": AUD, "tenant_claim": "academy"}
            ],
            "ON_FIRST_FEDERATED_LOGIN": "tests.test_auth_resource.make_user",
        }
    }
    with override_settings(SANDCORP_KIT=hooked):
        token = idp.token("new-1", scope="booking.read", tenant="hanbit")
        # 멤버십은 있으나 역할이 없다 — 통과는 하되 스코프 없음.
        assert _get(token).status_code == 403
        assert FederatedSubject.objects.get(sub="new-1").user.username == "fed-new-1"
        assert _get(token).status_code == 403
        assert User.objects.filter(username="fed-new-1").count() == 1
        blocked = idp.token("blocked-1", tenant="hanbit")
        assert _get(blocked).status_code == 401
    assert _rejected("unmapped_subject")


def test_inactive_user_and_membership(idp: FakeIssuer, teacher: Membership) -> None:
    token = idp.token("idp-teacher", scope="booking.read", tenant="hanbit")
    teacher.status = Membership.Status.DISABLED
    teacher.save()
    assert _get(token).status_code == 403
    teacher.user.is_active = False
    teacher.user.save()
    assert _get(token).status_code == 401
    assert _rejected("inactive_user")


def test_tenant_claim_and_header_must_agree(idp: FakeIssuer, teacher: Membership) -> None:
    Tenant.objects.create(slug="daon", name="다온")
    token = idp.token("idp-teacher", scope="booking.read", tenant="hanbit")
    assert _get(token, **{"X-Tenant": "hanbit"}).status_code == 200
    response = _get(token, **{"X-Tenant": "daon"})
    assert response.status_code == 400
    # 클레임이 없으면 헤더로 정하되, 멤버십이 없는 테넌트는 거부.
    bare = idp.token("idp-teacher", scope="booking.read")
    assert _get(bare, **{"X-Tenant": "daon"}).status_code == 403


def test_client_token_uses_assignments(idp: FakeIssuer, hanbit: Tenant) -> None:
    client = FederatedClient.objects.create(iss=ISS, client_id="report-bot", name="보고서 봇")
    token = idp.token("report-bot", client_id="report-bot", scope="booking.read", tenant="hanbit")
    assert _get(token).status_code == 403  # 배정 없음 → 빈 스코프
    ClientRoleAssignment.objects.create(
        client=client,
        tenant=hanbit,
        role=Role.objects.get(key="viewer", tenant__isnull=True),
        granted_at=datetime.now(UTC),
    )
    assert _get(token).status_code == 200
    stranger = idp.token("bot-x", client_id="bot-x", scope="booking.read", tenant="hanbit")
    assert _get(stranger).status_code == 401
    assert _rejected("unknown_client")
    client.active = False
    client.save()
    assert _get(token).status_code == 401


def _machine(idp: FakeIssuer, client_id: str, *, sub: str | None = None, **overrides: Any) -> str:
    """인증 서버의 `client_credentials` 토큰 모양 그대로.

    출처(인증 서버 공개 저장소): 클레임 `iss sub aud client_id scope iat exp jti
    acct` — `backend/tests/test_machine_clients.py`(`set(claims) == {...}`, `sub == "client:<id>"`),
    `backend/services/tokens.py`(`issue_access_token`), `backend/services/machine_clients.py`
    (`MACHINE_SUB_PREFIX = "client:"`), `docs/resource-server-token-validation.md` 12절(M1~M3).
    헤더 `typ` 은 `JWT`, 테넌트 클레임은 없다(테넌트는 `X-Tenant` 헤더로 고른다).
    """
    return idp.token(
        sub or f"client:{client_id}",
        client_id=client_id,
        scope="booking.read",
        typ="JWT",
        **{"acct": "machine"} | overrides,
    )


@pytest.fixture
def jwt_typ() -> Iterator[None]:
    """인증 서버는 액세스 토큰 헤더 `typ` 을 `JWT` 로 낸다 — 발급자 설정에 적어 준다."""
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(list[dict[str, object]], cast(dict[str, object], kit["AUTH"])["TRUSTED_ISSUERS"])[0][
        "typ"
    ] = ["at+jwt", "JWT"]
    with override_settings(SANDCORP_KIT=kit):
        yield


def test_prefixed_machine_token_maps_to_the_client_principal(
    idp: FakeIssuer, hanbit: Tenant, jwt_typ: None
) -> None:
    """#187 — `sub=client:<client_id>`(인증 서버)는 클라이언트 토큰이다. 사람 매핑(401
    unmapped_subject)으로 가지 않고 `FederatedClient(iss, client_id)` 배정이 스코프를 준다."""
    client = FederatedClient.objects.create(iss=ISS, client_id="Zf3k-abc", name="스모크")
    token = _machine(idp, "Zf3k-abc")
    where = {"X-Tenant": "hanbit"}
    assert _get(token, **where).status_code == 403  # 등록됐지만 배정 없음 → 빈 스코프
    ClientRoleAssignment.objects.create(
        client=client,
        tenant=hanbit,
        role=Role.objects.get(key="viewer", tenant__isnull=True),
        granted_at=datetime.now(UTC),
    )
    assert _get(token, **where).status_code == 200
    # 등록되지 않은 기계 클라이언트는 사람 매핑이 아니라 unknown_client.
    assert _get(_machine(idp, "nobody"), **where).status_code == 401
    assert _rejected("unknown_client")
    assert not _rejected("unmapped_subject")


def test_spoofed_machine_sub_is_not_a_client(
    idp: FakeIssuer, hanbit: Tenant, jwt_typ: None
) -> None:
    """사칭 꼴 — `client:` 로 시작하는 sub 라도 `client_id` 클레임이 그 뒤 값과 같지 않으면
    클라이언트가 아니다. 클라이언트 경로(unknown_client)가 아니라 사람 매핑으로 가고, 없으면 401."""
    FederatedClient.objects.create(iss=ISS, client_id="bot-x", name="봇")
    spoof = _machine(idp, "someone-else", sub="client:bot-x")
    assert _get(spoof, **{"X-Tenant": "hanbit"}).status_code == 401
    assert _rejected("unmapped_subject")
    assert not _rejected("unknown_client")


def _access(sub: str, client_id: str, **claims: object) -> AccessToken:
    issuer = TrustedIssuer(iss=ISS, jwks_uri=JWKS, audience=AUD)
    return AccessToken(
        issuer=issuer,
        sub=sub,
        client_id=client_id,
        scopes=frozenset(),
        raw_scopes=frozenset(),
        jti="j",
        iat=0,
        exp=1,
        kid="k",
        tenant=None,
        claims=claims,
    )


@pytest.mark.parametrize(
    ("sub", "client_id", "claims", "expected"),
    [
        ("client:Zf3k", "Zf3k", {"acct": "machine"}, True),  # 인증 서버 기계 토큰
        ("client:Zf3k", "Zf3k", {}, True),  # `acct` 를 안 내는 발급자도 접두어+client_id 로 판정
        ("Zf3k", "Zf3k", {}, True),  # RFC 9068 `sub` = `client_id` — 접두어 없는 꼴도 받는다
        ("client:bot-x", "other", {"acct": "machine"}, False),  # client_id 가 다르다
        ("client:", "", {}, False),  # 빈 client_id 는 클라이언트가 아니다
        ("client:Zf3k", "Zf3k", {"acct": "member"}, False),  # 사람 계정 표지가 있으면 아니다
        ("Zf3k", "Zf3k", {"acct": "member"}, False),
        ("m_01HZX0000000000000000000T1", "app-1", {"acct": "member"}, False),
        ("idp-teacher", "app-1", {}, False),
        ("CLIENT:Zf3k", "Zf3k", {}, False),  # 대소문자까지 글자 그대로
    ],
)
def test_is_client_follows_the_claims(
    sub: str, client_id: str, claims: dict[str, object], expected: bool
) -> None:
    assert _access(sub, client_id, **claims).is_client is expected


def test_human_tokens_are_unchanged(idp: FakeIssuer, teacher: Membership) -> None:
    token = idp.token("idp-teacher", client_id="app-1", scope="booking.read", tenant="hanbit")
    assert _get(token).status_code == 200


def test_key_rotation_and_jwks_outage(
    idp: FakeIssuer, teacher: Membership, clock: FixedClock
) -> None:
    assert _get(idp.token("idp-teacher", scope="booking.read", tenant="hanbit")).status_code == 200
    idp.rotate()
    assert _get(idp.token("idp-teacher", scope="booking.read", tenant="hanbit")).status_code == 200
    idp.serving = False
    clock.advance(601)
    fresh = idp.token("idp-teacher", scope="booking.read", tenant="hanbit")
    assert _get(fresh).status_code == 200  # 내려가도 캐시 키
    idp.rotate()
    unknown = idp.token("idp-teacher", scope="booking.read", tenant="hanbit")
    assert _get(unknown).status_code == 401
    assert _rejected("unknown_kid")


def test_tokens_never_reach_records(idp: FakeIssuer, teacher: Membership) -> None:
    good = idp.token("idp-teacher", scope="booking.read", tenant="hanbit")
    bad = idp.token("idp-teacher", tenant="hanbit", lifetime=-100)
    _get(good)
    _get(bad)
    dumped = str(list(AuditEvent.objects.values()))
    assert good not in dumped and bad not in dumped
    assert good.split(".")[2] not in dumped


def test_protected_resource_metadata(clock: FixedClock) -> None:
    assert metadata_url("https://api.academy.test/api") == (
        "https://api.academy.test/.well-known/oauth-protected-resource/api"
    )
    assert metadata_url("https://api.academy.test/") == (
        "https://api.academy.test/.well-known/oauth-protected-resource"
    )
    response = Client().get("/.well-known/oauth-protected-resource/api")
    assert response.json() == {
        "resource": AUD,
        "authorization_servers": ["https://api.academy.test", ISS],  # 키트 자신(K10)과 외부 IdP
        "bearer_methods_supported": ["header"],
        "scopes_supported": _demo_scopes(),  # 키트 자신의 몫
    }
    assert Client().get("/.well-known/oauth-protected-resource/nope").status_code == 404


def test_no_bearer_keeps_session_path(teacher: Membership) -> None:
    client = Client()
    client.force_login(teacher.user)
    assert client.get(BOOKINGS, headers={"X-Tenant": "hanbit"}).status_code == 200
    assert Client().get(BOOKINGS, headers={"Authorization": "Bearer "}).status_code in (401, 403)
