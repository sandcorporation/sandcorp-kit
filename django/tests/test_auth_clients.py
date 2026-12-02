"""자원 서버의 서비스 클라이언트 관리(`auth.clients`·`kit_clients federated`)."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import clients
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core import ops
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import (
    InsufficientScope,
    InvalidArgs,
    NoTenantContext,
    NotFound,
    NotPermitted,
)
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import Role
from sandcorp_kit.perm.roles import RoleProtected
from tests.people import member

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
BOOKINGS = "/api/bookings"
CLI = ops.system_principal("cli:test", "cli")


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
    info = clients.register_client(
        ISS, "report-bot", "viewer", tenant=hanbit, name="보고서 봇", principal=CLI
    )
    assert (info.active, [(r.tenant, r.role) for r in info.roles]) == (True, [("hanbit", "viewer")])
    assert _get(token).status_code == 200


def test_register_is_idempotent_and_records_only_changes(hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    again = clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    assert FederatedClient.objects.count() == ClientRoleAssignment.objects.count() == 1
    assert len(again.roles) == 1
    assert [e.action for e in _audit()] == ["auth.client.registered", "auth.client.role_assigned"]
    # 다른 역할을 더하면 같은 클라이언트에 배정만 는다.
    clients.register_client(ISS, "report-bot", "staff", tenant=hanbit, principal=CLI)
    assert FederatedClient.objects.count() == 1
    assert ClientRoleAssignment.objects.count() == 2
    assert [e.action for e in _audit()][2:] == ["auth.client.role_assigned"]


def test_disabled_client_is_rejected_and_can_be_enabled(idp: FakeIssuer, hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    token = _token(idp)
    assert _get(token).status_code == 200
    assert clients.disable_client(ISS, "report-bot", principal=CLI).active is False
    assert _get(token).status_code == 401
    assert AuditEvent.objects.filter(action="auth.token.rejected", meta__reason="unknown_client")
    assert clients.enable_client(ISS, "report-bot", principal=CLI).active is True
    assert _get(token).status_code == 200
    # 이미 그 상태면 기록도 없다.
    clients.enable_client(ISS, "report-bot", principal=CLI)
    actions = [e.action for e in _audit()]
    assert actions.count("auth.client.disabled") == actions.count("auth.client.enabled") == 1


def test_removed_role_takes_the_scopes_away(idp: FakeIssuer, hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    token = _token(idp)
    assert _get(token).status_code == 200
    info = clients.remove_role(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    assert info.roles == ()
    assert FederatedClient.objects.filter(client_id="report-bot", active=True).exists()
    assert _get(token).status_code == 403  # 클라이언트는 있으나 스코프가 빈 집합
    removed = [e for e in _audit() if e.action == "auth.client.role_removed"]
    assert len(removed) == 1
    assert removed[0].changes == {"roles": [["viewer"], []]}
    clients.remove_role(
        ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI
    )  # 없는 배정은 그대로
    assert len([e for e in _audit() if e.action == "auth.client.role_removed"]) == 1


def test_unknown_role_and_unknown_issuer_are_refused(hanbit: Tenant) -> None:
    with pytest.raises(InvalidArgs):
        clients.register_client(ISS, "report-bot", "no-such-role", tenant=hanbit, principal=CLI)
    with pytest.raises(InvalidArgs):
        clients.register_client(
            "https://evil.test", "report-bot", "viewer", tenant=hanbit, principal=CLI
        )
    with pytest.raises(InvalidArgs):
        clients.register_client(ISS, "", "viewer", tenant=hanbit, principal=CLI)
    assert not FederatedClient.objects.exists()  # 거부한 호출은 클라이언트 행도 남기지 않는다
    assert _audit() == []
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    with pytest.raises(InvalidArgs):
        clients.remove_role(ISS, "report-bot", "no-such-role", tenant=hanbit, principal=CLI)
    with pytest.raises(NotFound):
        clients.disable_client(ISS, "other-bot", principal=CLI)
    with pytest.raises(NotFound):
        clients.remove_role(ISS, "other-bot", "viewer", tenant=hanbit, principal=CLI)


def test_audit_names_who_what_and_holds_no_secret(idp: FakeIssuer, hanbit: Tenant) -> None:
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    clients.disable_client(ISS, "report-bot", principal=CLI)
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
    clients.register_client(ISS, "svc-bot", "viewer", tenant=hanbit, name="명령", principal=CLI)
    clients.register_client(ISS, "svc-bot", "staff", tenant=hanbit, principal=CLI)
    clients.remove_role(ISS, "svc-bot", "staff", tenant=hanbit, principal=CLI)
    clients.disable_client(ISS, "svc-bot", principal=CLI)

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
        clients.register_client(ISS, "report-bot", "viewer", principal=CLI)
    with with_tenant(hanbit):
        info = clients.register_client(ISS, "report-bot", "viewer", principal=CLI)
    assert info.roles == (clients.ClientRole("hanbit", "viewer"),)


# --- 주체·권한(#175 리뷰) ---------------------------------------------------------------


def _user(tenant: Tenant, *scopes: str, membership_id: int | None = None) -> Principal:
    return Principal(
        iss="kit:session",
        sub="admin",
        kind="user",
        via="web",
        tenant_id=tenant.pk,
        membership_id=membership_id,
        scopes=frozenset(scopes),
    )


def test_write_functions_need_a_principal(hanbit: Tenant) -> None:
    with pytest.raises(TypeError):
        clients.register_client(ISS, "bot", "viewer", tenant=hanbit)  # type: ignore[call-arg]
    clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)
    with pytest.raises(TypeError):
        clients.remove_role(ISS, "bot", "viewer", tenant=hanbit)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        clients.disable_client(ISS, "bot")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        clients.enable_client(ISS, "bot")  # type: ignore[call-arg]
    assert FederatedClient.objects.get(client_id="bot").active is True


def test_narrow_principal_cannot_assign_a_wider_role(hanbit: Tenant) -> None:
    narrow = _user(hanbit, "member.manage", "booking.read")
    clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=narrow)  # 상한 안
    with pytest.raises(RoleProtected):
        clients.register_client(ISS, "bot", "staff", tenant=hanbit, principal=narrow)
    with pytest.raises(RoleProtected):
        clients.register_client(ISS, "bot2", "owner", tenant=hanbit, principal=narrow)
    assert [c.client_id for c in clients.list_clients()] == ["bot"]
    assert ClientRoleAssignment.objects.count() == 1
    refused = AuditEvent.objects.filter(kind="security", action="member.manage")
    assert sorted(e.meta["reason"] for e in refused) == ["delegation_ceiling", "owner_only"]


def test_owner_role_goes_only_to_owners(hanbit: Tenant) -> None:
    boss = member(hanbit, "boss", "owner")
    owner = _user(hanbit, "*", membership_id=boss.pk)
    clients.register_client(ISS, "bot", "owner", tenant=hanbit, principal=owner)
    deputy = _user(hanbit, "*")  # owner 스코프지만 owner 멤버십이 없다
    with pytest.raises(RoleProtected):
        clients.remove_role(ISS, "bot", "owner", tenant=hanbit, principal=deputy)
    assert ClientRoleAssignment.objects.count() == 1
    clients.remove_role(ISS, "bot", "owner", tenant=hanbit, principal=owner)
    assert ClientRoleAssignment.objects.count() == 0


def test_principal_without_member_manage_is_refused(hanbit: Tenant) -> None:
    reader = _user(hanbit, "booking.read")
    with pytest.raises(InsufficientScope):
        clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=reader)
    assert not FederatedClient.objects.exists()
    clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)
    with pytest.raises(InsufficientScope):
        clients.remove_role(ISS, "bot", "viewer", tenant=hanbit, principal=reader)
    assert ClientRoleAssignment.objects.count() == 1


def test_principal_of_another_tenant_is_refused(hanbit: Tenant) -> None:
    daon = Tenant.objects.create(slug="daon", name="다온")
    outsider = _user(daon, "member.manage", "booking.read")
    with pytest.raises(InsufficientScope):
        clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=outsider)
    assert not FederatedClient.objects.exists()


def test_only_the_operator_switches_a_client_globally(hanbit: Tenant) -> None:
    clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)
    boss = member(hanbit, "boss", "owner")
    owner = _user(hanbit, "*", membership_id=boss.pk)
    for principal in (owner, _user(hanbit, "member.manage")):
        with pytest.raises(NotPermitted):
            clients.disable_client(ISS, "bot", principal=principal)
    assert FederatedClient.objects.get(client_id="bot").active is True
    clients.disable_client(ISS, "bot", principal=CLI)
    with pytest.raises(NotPermitted):
        clients.enable_client(ISS, "bot", principal=owner)
    assert FederatedClient.objects.get(client_id="bot").active is False


def test_service_audit_names_the_given_principal(hanbit: Tenant) -> None:
    admin = _user(hanbit, "member.manage", "booking.read")
    clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=admin)
    assert {(e.actor_sub, e.actor_kind, e.via) for e in _audit()} == {("admin", "user", "web")}


def test_command_audit_actor_is_the_cli(hanbit: Tenant) -> None:
    out = StringIO()
    args = (ISS, "bot", "viewer", "--tenant", "hanbit")
    call_command("kit_clients", "federated", "add", *args, stdout=out)
    call_command("kit_clients", "federated", "disable", ISS, "bot", stdout=out)
    rows = _audit()
    assert len(rows) == 3
    assert {(e.via, e.actor_sub, e.actor_kind) for e in rows} == {
        ("cli", "cli:kit_clients", "system")
    }


def test_global_client_records_stay_out_of_the_context_tenant(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        clients.register_client(ISS, "bot", "viewer", principal=CLI)
        clients.disable_client(ISS, "bot", principal=CLI)
        clients.enable_client(ISS, "bot", principal=CLI)
    by_action = {e.action: e for e in _audit()}
    assert by_action["auth.client.registered"].tenant_id is None
    assert by_action["auth.client.disabled"].tenant_id is None
    assert by_action["auth.client.enabled"].tenant_id is None
    assert by_action["auth.client.role_assigned"].tenant_id == hanbit.pk


def test_reregistering_with_another_name_is_refused(hanbit: Tenant) -> None:
    clients.register_client(ISS, "bot", "viewer", tenant=hanbit, name="보고서 봇", principal=CLI)
    with pytest.raises(InvalidArgs):
        clients.register_client(ISS, "bot", "staff", tenant=hanbit, name="다른 이름", principal=CLI)
    assert FederatedClient.objects.get(client_id="bot").name == "보고서 봇"
    assert ClientRoleAssignment.objects.count() == 1  # 거부한 호출은 역할도 남기지 않는다
    # 이름을 주지 않았거나 같으면 그대로 받는다.
    clients.register_client(ISS, "bot", "staff", tenant=hanbit, principal=CLI)
    clients.register_client(ISS, "bot", "staff", tenant=hanbit, name="보고서 봇", principal=CLI)
    assert ClientRoleAssignment.objects.count() == 2


def test_calls_report_whether_anything_changed(hanbit: Tenant) -> None:
    first = clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)
    assert first.changed is True
    assert (
        clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI).changed is False
    )
    assert (
        clients.register_client(ISS, "bot", "staff", tenant=hanbit, principal=CLI).changed is True
    )
    assert clients.disable_client(ISS, "bot", principal=CLI).changed is True
    assert clients.disable_client(ISS, "bot", principal=CLI).changed is False
    assert clients.enable_client(ISS, "bot", principal=CLI).changed is True
    assert clients.enable_client(ISS, "bot", principal=CLI).changed is False
    assert clients.remove_role(ISS, "bot", "staff", tenant=hanbit, principal=CLI).changed is True
    assert clients.remove_role(ISS, "bot", "staff", tenant=hanbit, principal=CLI).changed is False
    assert all(c.changed is False for c in clients.list_clients())


def test_command_says_unchanged_when_nothing_changed(hanbit: Tenant) -> None:
    def run(*args: str) -> str:
        out = StringIO()
        call_command("kit_clients", "federated", *args, stdout=out)
        return out.getvalue().strip()

    add = (ISS, "bot", "viewer", "--tenant", "hanbit")
    assert run("add", *add) == f"added {ISS} bot viewer"
    assert run("add", *add) == f"unchanged {ISS} bot viewer"
    assert run("disable", ISS, "bot") == f"disabled {ISS} bot"
    assert run("disable", ISS, "bot") == f"unchanged {ISS} bot"
    assert run("enable", ISS, "bot") == f"enabled {ISS} bot"
    assert run("enable", ISS, "bot") == f"unchanged {ISS} bot"
    assert run("remove-role", *add) == f"removed-role {ISS} bot viewer"
    assert run("remove-role", *add) == f"unchanged {ISS} bot viewer"


def test_tenant_flag_is_required_in_multi_mode_and_defaults_in_single_mode(hanbit: Tenant) -> None:
    args = ("kit_clients", "federated", "add", ISS, "bot", "viewer")
    with pytest.raises(CommandError):
        call_command(*args)
    assert not FederatedClient.objects.exists()
    single = {**settings.SANDCORP_KIT, "TENANCY": "single"}
    with override_settings(SANDCORP_KIT=single):
        call_command(*args, stdout=StringIO())
        info = clients.list_clients()[0]
    assert info.roles == (clients.ClientRole("default", "viewer"),)


def test_another_tenants_role_is_refused(hanbit: Tenant) -> None:
    daon = Tenant.objects.create(slug="daon", name="다온")
    Role.objects.create(tenant=daon, key="daon-only", name="다온 전용", scopes=["booking.read"])
    with pytest.raises(InvalidArgs):
        clients.register_client(ISS, "bot", "daon-only", tenant=hanbit, principal=CLI)
    with pytest.raises(CommandError):
        call_command(
            "kit_clients", "federated", "add", ISS, "bot", "daon-only", "--tenant", "hanbit"
        )
    assert not FederatedClient.objects.exists()
    clients.register_client(ISS, "bot", "daon-only", tenant=daon, principal=CLI)  # 제 테넌트면 된다
    assert ClientRoleAssignment.objects.count() == 1


def test_assignments_do_not_leak_between_tenants(idp: FakeIssuer, hanbit: Tenant) -> None:
    daon = Tenant.objects.create(slug="daon", name="다온")
    clients.register_client(ISS, "report-bot", "viewer", tenant=daon, principal=CLI)
    token = _token(idp)  # tenant=hanbit 토큰
    assert _get(token).status_code == 403  # 다온의 배정은 한빛에서 힘이 없다
    clients.register_client(ISS, "report-bot", "viewer", tenant=hanbit, principal=CLI)
    assert _get(token).status_code == 200
    clients.remove_role(ISS, "report-bot", "viewer", tenant=daon, principal=CLI)
    assert _get(token).status_code == 200  # 한빛 것은 그대로
    (info,) = clients.list_clients()
    assert info.roles == (clients.ClientRole("hanbit", "viewer"),)
    removed = [e for e in _audit() if e.action == "auth.client.role_removed"]
    assert [(e.tenant_id, e.meta["tenant"]) for e in removed] == [(daon.pk, "daon")]


def test_a_lost_creation_race_reads_the_winner_again(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """같은 새 클라이언트의 동시 등록 — MySQL REPEATABLE READ 에서 `IntegrityError` 로 지는 쪽."""

    def lose_the_race(**kwargs: object) -> tuple[FederatedClient, bool]:
        # 다른 연결이 먼저 넣고 커밋한 상황: 읽기는 못 보고 삽입은 부딪힌다.
        FederatedClient.objects.bulk_create([FederatedClient(iss=ISS, client_id="bot", name="")])
        raise IntegrityError("duplicate")

    monkeypatch.setattr(FederatedClient.objects, "get_or_create", lose_the_race)
    info = clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)
    assert (info.client_id, [r.role for r in info.roles]) == ("bot", ["viewer"])
    assert FederatedClient.objects.count() == 1
    assert [e.action for e in _audit()] == ["auth.client.role_assigned"]  # 만든 쪽만 registered


def test_a_lost_assignment_race_is_idempotent(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients.register_client(ISS, "bot", "staff", tenant=hanbit, principal=CLI)
    client = FederatedClient.objects.get(client_id="bot")
    viewer = Role.objects.get(key="viewer", tenant__isnull=True)

    def lose_the_race(**kwargs: object) -> tuple[ClientRoleAssignment, bool]:
        ClientRoleAssignment.objects.bulk_create(
            [ClientRoleAssignment(client=client, tenant=hanbit, role=viewer, granted_at=now())]
        )
        raise IntegrityError("duplicate")

    monkeypatch.setattr(ClientRoleAssignment.objects, "get_or_create", lose_the_race)
    info = clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)
    assert info.changed is False
    assert ClientRoleAssignment.objects.count() == 2
    assert [e.action for e in _audit()] == ["auth.client.registered", "auth.client.role_assigned"]
