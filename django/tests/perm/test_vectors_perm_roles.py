"""`spec/vectors/perm/roles.json` — 역할 보호 규칙과 보안 기록.

실행기는 사례마다 픽스처를 새로 깔고(전역 역할은 선언으로 바꾸고 동기화), 주체를 만들어
서비스 함수를 부른다. 거부면 역할·배정·멤버십 상태가 그대로인지도 본다.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.test import override_settings

from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm import roles
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.perm.sync import sync_roles
from tests.shared_rows import shared_fixture
from tests.vectors import Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("perm/roles.json")
INPUTS = {"context", "actor", "op", "member", "role", "scopes", "from", "key"}


@dataclass
class World:
    tenants: dict[str, Tenant] = field(default_factory=dict)
    members: dict[str, Membership] = field(default_factory=dict)


def _declared_roles() -> Any:
    """벡터가 정한 전역 역할 선언으로 설정을 바꾼다(`override_settings`)."""
    declared = {k: {"name": k, "scopes": v} for k, v in VECTOR["fixtures"]["global_roles"].items()}
    return override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "PERM": {"ROLES": declared}})


def _build_world() -> World:
    with _declared_roles():
        sync_roles()
        return _build(VECTOR["fixtures"])


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    with _declared_roles():
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


def _build(fx: dict[str, Any]) -> World:  # Any: JSON 경계
    w = World()
    for name, t in fx["tenants"].items():
        w.tenants[name] = Tenant.objects.create(slug=t["slug"], name=name)
    for key, r in fx["tenant_roles"].items():
        Role.objects.create(tenant=w.tenants[r["tenant"]], key=key, name=key, scopes=r["scopes"])
    for name, m in fx["members"].items():
        tenant = w.tenants[m["tenant"]]
        user = User.objects.create(username=name)
        membership = Membership.objects.create(tenant=tenant, user=user, status=m["status"])
        for key in m["roles"]:
            role = Role.objects.filter(key=key, tenant=tenant).first() or Role.objects.get(
                key=key, tenant__isnull=True
            )
            RoleAssignment.objects.create(membership=membership, role=role)
        w.members[name] = membership
    return w


def _principal(w: World, actor: str, tenant: Tenant) -> Principal:
    if actor == "system":
        return Principal(
            iss="kit:system",
            sub="system",
            kind="system",
            via="job",
            tenant_id=tenant.pk,
            scopes=frozenset({"*"}),
        )
    m = w.members[actor]
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
        display=actor,
    )


def _snapshot() -> tuple[object, ...]:
    return (
        sorted(RoleAssignment.objects.values_list("membership_id", "role__key")),
        sorted((r.tenant_id or "", r.key, tuple(r.scopes)) for r in Role.objects.all()),
        sorted(Membership.objects.values_list("pk", "status")),
    )


def _run(w: World, case: Case, principal: Principal) -> tuple[int, dict[str, object]]:
    member = w.members[case["member"]].pk if "member" in case else 0
    match case["op"]:
        case "list":
            return 200, {"keys": [r.key for r in roles.list_roles(principal)]}
        case "assign":
            return 200, {"roles": roles.assign_role(principal, member, case["role"])}
        case "unassign":
            return 200, {"roles": roles.unassign_role(principal, member, case["role"])}
        case "disable":
            return 200, {"membership_status": roles.disable_membership(principal, member).status}
        case "enable":
            return 200, {"membership_status": roles.enable_membership(principal, member).status}
        case "update":
            role = roles.update_role(principal, case["role"], scopes=case["scopes"])
            return 200, {"role": {"key": role.key, "scopes": sorted(role.scopes)}}
        case "clone":
            role = roles.clone_role(principal, case["from"], case["key"], case["key"])
            return 201, {"role": {"key": role.key, "scopes": sorted(role.scopes)}}
        case op:
            pytest.fail(f"모르는 op {op!r}")


@pytest.mark.parametrize("case", cases(VECTOR, INPUTS))
def test_vector(world: World, case: Case) -> None:
    tenant = world.tenants[case["context"]]
    principal = _principal(world, case["actor"], tenant)
    rid = f"vec-{case['name']}"
    before = _snapshot()
    with with_tenant(tenant), audit_context(principal, request_id=rid):
        try:
            status, got = _run(world, case, principal)
        except KitError as error:
            status, got = error.status, {"error": error.code}
    rows = list(AuditEvent.objects.filter(request_id=rid, kind="security"))
    got["status"] = status
    got["security"] = {"action": rows[0].action, "reason": rows[0].meta["reason"]} if rows else None
    assert len(rows) <= 1
    assert got == case["expect"]
    if "error" in got:
        assert _snapshot() == before, "거부됐는데 역할·배정·멤버십이 바뀌었다"
