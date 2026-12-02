"""자원 서버의 서비스 클라이언트 관리(`auth.clients`·`kit_clients federated`)."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import clients
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NoTenantContext, NotFound
from sandcorp_kit.core.models import Tenant

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
BOOKINGS = "/api/bookings"


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        issuer = FakeIssuer(ISS, JWKS, audience=AUD, tenant_claim="academy")
        clear_jwks_caches()
        with use_network(issuer.network):
            yield issuer
        clear_jwks_caches()


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _token(idp: FakeIssuer, client_id: str = "report-bot") -> str:
    return idp.token(client_id, client_id=client_id, scope="booking.read", tenant="hanbit")


def _get(token: str) -> "Response":
    return Client().get(BOOKINGS, headers={"Authorization": f"Bearer {token}"})


def _audit(prefix: str = "auth.client.") -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action__startswith=prefix).order_by("at", "pk"))


def test_registered_client_token_is_accepted(idp: FakeIssuer, hanbit: Tenant) -> None:
    token = _token(idp)
    assert _get(token).status_code == 401  # 등록 전
    info = clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, name="보고서 봇")
    assert (info.active, [(r.tenant, r.role) for r in info.roles]) == (True, [("hanbit", "viewer")])
    assert _get(token).status_code == 200


def test_register_is_idempotent_and_records_only_changes(hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit)
    again = clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit)
    assert FederatedClient.objects.count() == ClientRoleAssignment.objects.count() == 1
    assert len(again.roles) == 1
    assert [e.action for e in _audit()] == ["auth.client.registered", "auth.client.role_assigned"]
    # 다른 역할을 더하면 같은 클라이언트에 배정만 는다.
    clients.register_client(ISS, "report-bot", "staff", tenant=hanbit)
    assert FederatedClient.objects.count() == 1
    assert ClientRoleAssignment.objects.count() == 2
    assert [e.action for e in _audit()][2:] == ["auth.client.role_assigned"]


def test_disabled_client_is_rejected_and_can_be_enabled(idp: FakeIssuer, hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit)
    token = _token(idp)
    assert _get(token).status_code == 200
    assert clients.disable_client(ISS, "report-bot").active is False
    assert _get(token).status_code == 401
    assert AuditEvent.objects.filter(action="auth.token.rejected", meta__reason="unknown_client")
    assert clients.enable_client(ISS, "report-bot").active is True
    assert _get(token).status_code == 200
    # 이미 그 상태면 기록도 없다.
    clients.enable_client(ISS, "report-bot")
    actions = [e.action for e in _audit()]
    assert actions.count("auth.client.disabled") == actions.count("auth.client.enabled") == 1


def test_removed_role_takes_the_scopes_away(idp: FakeIssuer, hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit)
    token = _token(idp)
    assert _get(token).status_code == 200
    info = clients.remove_role(ISS, "report-bot", "viewer", tenant=hanbit)
    assert info.roles == ()
    assert FederatedClient.objects.filter(client_id="report-bot", active=True).exists()
    assert _get(token).status_code == 403  # 클라이언트는 있으나 스코프가 빈 집합
    removed = [e for e in _audit() if e.action == "auth.client.role_removed"]
    assert len(removed) == 1
    assert removed[0].changes == {"roles": [["viewer"], []]}
    clients.remove_role(ISS, "report-bot", "viewer", tenant=hanbit)  # 없는 배정은 그대로
    assert len([e for e in _audit() if e.action == "auth.client.role_removed"]) == 1


def test_unknown_role_and_unknown_issuer_are_refused(hanbit: Tenant) -> None:
    with pytest.raises(InvalidArgs):
        clients.register_client(ISS, "report-bot", "no-such-role", tenant=hanbit)
    with pytest.raises(InvalidArgs):
        clients.register_client("https://evil.test", "report-bot", "viewer", tenant=hanbit)
    with pytest.raises(InvalidArgs):
        clients.register_client(ISS, "", "viewer", tenant=hanbit)
    assert not FederatedClient.objects.exists()  # 거부한 호출은 클라이언트 행도 남기지 않는다
    assert _audit() == []
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit)
    with pytest.raises(InvalidArgs):
        clients.remove_role(ISS, "report-bot", "no-such-role", tenant=hanbit)
    with pytest.raises(NotFound):
        clients.disable_client(ISS, "other-bot")
    with pytest.raises(NotFound):
        clients.remove_role(ISS, "other-bot", "viewer", tenant=hanbit)


def test_audit_names_who_what_and_holds_no_secret(idp: FakeIssuer, hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit)
    clients.disable_client(ISS, "report-bot")
    token = _token(idp)
    _get(token)
    rows = _audit()
    # 시계를 고정해 두어 같은 시각의 기록은 순서가 정해지지 않는다 — 종류로 가른다.
    assert sorted(e.action for e in rows) == [
        "auth.client.disabled",
        "auth.client.registered",
        "auth.client.role_assigned",
    ]
    by_action = {e.action: e for e in rows}
    assigned = by_action["auth.client.role_assigned"]
    assert assigned.meta == {
        "iss": ISS,
        "client_id": "report-bot",
        "role": "viewer",
        "tenant": "hanbit",
    }
    assert (assigned.actor_kind, assigned.target_type) == ("system", "kit_auth.FederatedClient")
    assert assigned.tenant_id == hanbit.pk
    assert by_action["auth.client.disabled"].changes == {"active": [True, False]}
    dump = json.dumps(
        [[e.meta, e.changes, e.target_id] for e in AuditEvent.objects.all()], default=str
    )
    assert token not in dump
    assert "secret" not in dump.lower()


def test_command_and_service_function_agree(hanbit: Tenant) -> None:
    out = StringIO()

    def run(*args: str) -> str:
        out.seek(0)
        out.truncate()
        call_command("kit_clients", "federated", *args, stdout=out)
        return out.getvalue()

    run("add", ISS, "cmd-bot", "viewer", "--tenant", "hanbit", "--name", "명령")
    run("add", ISS, "cmd-bot", "staff", "--tenant", "hanbit")
    run("remove-role", ISS, "cmd-bot", "staff", "--tenant", "hanbit")
    run("disable", ISS, "cmd-bot")
    clients.register_client(ISS, "svc-bot", "viewer", tenant=hanbit, name="명령")
    clients.register_client(ISS, "svc-bot", "staff", tenant=hanbit)
    clients.remove_role(ISS, "svc-bot", "staff", tenant=hanbit)
    clients.disable_client(ISS, "svc-bot")

    by_id = {c.client_id: c for c in clients.list_clients()}
    cmd, svc = by_id["cmd-bot"], by_id["svc-bot"]
    assert (cmd.name, cmd.active, cmd.roles) == (svc.name, svc.active, svc.roles)
    assert cmd.roles == (clients.ClientRole("hanbit", "viewer"),) and cmd.active is False

    def shape(client_id: str) -> list[tuple[str, object, object]]:
        target = FederatedClient.objects.get(client_id=client_id).pk
        events = AuditEvent.objects.filter(target_id=str(target)).order_by("at", "pk")
        return sorted(((e.action, e.changes, e.meta.get("role")) for e in events), key=repr)

    assert shape("cmd-bot") == shape("svc-bot")
    assert "disabled" in run("list", "--iss", ISS) and "hanbit:viewer" in run("list")
    assert run("enable", ISS, "cmd-bot").startswith("enabled")
    assert "active" in run("list")


def test_command_refuses_like_the_service(hanbit: Tenant) -> None:
    with pytest.raises(CommandError):
        call_command("kit_clients", "federated", "add", ISS, "bot", "nope", "--tenant", "hanbit")
    with pytest.raises(CommandError):
        call_command("kit_clients", "federated", "add", "https://evil.test", "bot", "viewer")
    with pytest.raises(CommandError):
        call_command("kit_clients", "federated", "add", ISS, "bot", "viewer", "--tenant", "zzz")
    with pytest.raises(CommandError):
        call_command("kit_clients", "federated", "disable", ISS, "ghost")
    assert not FederatedClient.objects.exists()


def test_tenant_defaults_to_the_context_tenant(hanbit: Tenant) -> None:
    with pytest.raises(NoTenantContext):
        clients.register_client(ISS, "report-bot", "viewer")
    with with_tenant(hanbit):
        info = clients.register_client(ISS, "report-bot", "viewer")
    assert info.roles == (clients.ClientRole("hanbit", "viewer"),)
