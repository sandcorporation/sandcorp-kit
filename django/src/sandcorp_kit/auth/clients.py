"""자원 서버의 서비스 클라이언트 관리(spec/modules/auth.md 「서비스 클라이언트 관리」).

바깥 발급자의 `client_credentials` 토큰(`sub` = `client:<client_id>` 또는 `client_id`)은
`FederatedClient(iss, client_id)` 가 켜져 있고 그 테넌트의 `ClientRoleAssignment` 역할이
스코프를 줄 때만 통한다. 이 모듈이 그 행을 만들고 고치는 **유일한 입구**다 —
`kit_clients federated …` 명령도 앱 코드도 여기를 부른다.

- 등록 `register_client`: 클라이언트가 없으면 만들고 역할을 배정한다. 같은 호출은 멱등.
- 해제 `remove_role`, 끄기·켜기 `disable_client`·`enable_client`, 목록 `list_clients`.
- `iss` 는 `TRUSTED_ISSUERS` 에 있는 것만 등록한다(`trusted_issuers()` 재사용). 역할은 그 테넌트에
  보이는 `kit_perm.Role`(전역 + 그 테넌트) 만 받는다. 둘 다 틀리면 `InvalidArgs`(400).
- 쓰기 함수는 `principal` 을 키워드 필수 인자로 받는다. 테넌트 역할 배정·해제는 `perm.roles` 의
  `assign_role`·`unassign_role` 과 같은 지킴을 지나고, 전역 끄기·켜기는 운영자(`system` 주체)만
  한다.
- 바뀐 것마다 변경 기록(`auth.client.*`)을 남긴다 — 행위자는 넘긴 `principal`
  (명령은 `cli:kit_clients`).
  전역 행(클라이언트 등록·끄기·켜기)의 기록은 테넌트가 없다. `iss`·`client_id`·`role`·테넌트만 담고
  토큰·비밀은 다루지 않는다. 바뀐 것이 없으면 기록도 없다.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from django.db import IntegrityError, transaction

from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.record import JSONValue, record_change
from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient
from sandcorp_kit.auth.tokens import trusted_issuers
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import Role
from sandcorp_kit.perm.roles import authorize_client_role, visible_roles_by_key

__all__ = [
    "ClientInfo",
    "ClientRole",
    "disable_client",
    "enable_client",
    "list_clients",
    "register_client",
    "remove_role",
]


@dataclass(frozen=True, slots=True, order=True)
class ClientRole:
    tenant: str  # 테넌트 slug
    role: str  # 역할 키


@dataclass(frozen=True, slots=True)
class ClientInfo:
    iss: str
    client_id: str
    name: str
    active: bool
    roles: tuple[ClientRole, ...]
    changed: bool = False  # 이 호출이 무언가를 바꿨나(멱등 호출이면 거짓). 목록은 늘 거짓


def _check_issuer(iss: str) -> None:
    if iss not in {issuer.iss for issuer in trusted_issuers()}:
        raise InvalidArgs("믿는 발급자가 아니다")


def _find_role(tenant: Tenant, key: str) -> Role:
    for role in visible_roles_by_key(tenant, key):
        return role
    raise InvalidArgs(f"없는 역할: {key}")


def _find_client(iss: str, client_id: str) -> FederatedClient:
    found = FederatedClient.objects.filter(iss=iss, client_id=client_id).first()
    if found is None:
        raise NotFound("등록되지 않은 클라이언트")
    return found


def _role_keys(client: FederatedClient, tenant: Tenant) -> list[str]:
    rows = ClientRoleAssignment.objects.filter(client=client, tenant=tenant)
    return sorted(rows.values_list("role__key", flat=True))


def _jv(keys: Sequence[str]) -> list[JSONValue]:
    return [*keys]


def _meta(client: FederatedClient, **extra: str) -> dict[str, object]:
    return {"iss": client.iss, "client_id": client.client_id, **extra}


def _info(client: FederatedClient, *, changed: bool = False) -> ClientInfo:
    rows = ClientRoleAssignment.objects.filter(client=client).select_related("tenant", "role")
    roles = sorted(ClientRole(row.tenant.slug, row.role.key) for row in rows)
    return ClientInfo(
        client.iss, client.client_id, client.name, client.active, tuple(roles), changed
    )


def _get_or_create_client(iss: str, client_id: str, name: str) -> tuple[FederatedClient, bool]:
    try:
        return FederatedClient.objects.get_or_create(
            iss=iss, client_id=client_id, defaults={"name": name}
        )
    except IntegrityError:
        # 같은 새 클라이언트를 다른 연결이 먼저 넣고 커밋했다. MySQL REPEATABLE READ 의 일반 읽기는
        # 그 행을 못 보므로(`get_or_create` 가 원래 오류를 그대로 올린다) 잠그는 읽기로 다시 읽는다.
        found = (
            FederatedClient.objects.select_for_update().filter(iss=iss, client_id=client_id).first()
        )
        if found is None:
            raise
        return found, False


def _assign(client: FederatedClient, tenant: Tenant, role: Role) -> bool:
    try:
        _, created = ClientRoleAssignment.objects.get_or_create(
            client=client, tenant=tenant, role=role, defaults={"granted_at": now()}
        )
    except IntegrityError:
        found = (
            ClientRoleAssignment.objects.select_for_update()
            .filter(client=client, tenant=tenant, role=role)
            .first()
        )
        if found is None:
            raise
        return False
    return created


@contextmanager
def _acting(principal: Principal) -> Iterator[None]:
    """감사 행위자를 `principal` 로 한다(요청 문맥의 `request_id`·`ip`·`meta` 는 이어받는다)."""
    outer = current_audit_context()
    with audit_context(principal, inherit=outer, meta=None if outer is None else outer.meta):
        yield


def _require_operator(principal: Principal, action: str) -> None:
    """전역 끄기·켜기는 운영자(`system` 주체 — 운영 명령)만. 테넌트 관리자도 못 한다."""
    if principal.kind != "system":
        raise refuse(
            NotPermitted("서비스 클라이언트 끄기·켜기는 운영자만 할 수 있다"),
            action,
            "operator_only",
        )


def register_client(
    iss: str,
    client_id: str,
    role: str,
    *,
    principal: Principal,
    tenant: Tenant | None = None,
    name: str = "",
) -> ClientInfo:
    """클라이언트가 없으면 만들고(켜진 채) `tenant`(없으면 문맥 테넌트)에 역할을 배정한다.

    배정은 `perm.roles.assign_role` 과 같은 지킴(`member.manage`·owner 역할·위임 상한)을 지난다.
    이미 있는 클라이언트를 다른 `name` 으로 다시 등록하면 `InvalidArgs`(이름이 비면 묻지 않는다).
    """
    with _acting(principal):
        _check_issuer(iss)
        if not client_id or client_id != client_id.strip():
            raise InvalidArgs("client_id 가 비었거나 앞뒤에 공백이 있다")
        where = tenant if tenant is not None else current_tenant()
        found = _find_role(where, role)
        authorize_client_role(principal, where, found)
        with transaction.atomic():
            client, created = _get_or_create_client(iss, client_id, name)
            if not created and name and name != client.name:
                raise InvalidArgs("이미 다른 이름으로 등록된 클라이언트다")
            if created:
                record_change(
                    "auth.client.registered",
                    target_type=FederatedClient._meta.label,
                    target_id=client.pk,
                    changes={"active": [None, True]},
                    meta=_meta(client),
                    global_row=True,
                )
            assigned = _assign(client, where, found)
            if assigned:
                after = _role_keys(client, where)
                record_change(
                    "auth.client.role_assigned",
                    target_type=FederatedClient._meta.label,
                    target_id=client.pk,
                    changes={"roles": [_jv([k for k in after if k != found.key]), _jv(after)]},
                    meta=_meta(client, role=found.key, tenant=where.slug),
                    tenant_id=where.pk,
                )
            return _info(client, changed=created or assigned)


def remove_role(
    iss: str, client_id: str, role: str, *, principal: Principal, tenant: Tenant | None = None
) -> ClientInfo:
    """역할 배정을 푼다. 배정이 없으면 그대로. 클라이언트 행은 남는다(끄기는 `disable_client`).

    `perm.roles.unassign_role` 과 같은 지킴(`member.manage`·owner 역할)을 지난다.
    """
    with _acting(principal):
        client = _find_client(iss, client_id)
        where = tenant if tenant is not None else current_tenant()
        found = _find_role(where, role)
        authorize_client_role(principal, where, found, assign=False)
        with transaction.atomic():
            before = _role_keys(client, where)
            deleted, _ = ClientRoleAssignment.objects.filter(
                client=client, tenant=where, role=found
            ).delete()
            if deleted:
                record_change(
                    "auth.client.role_removed",
                    target_type=FederatedClient._meta.label,
                    target_id=client.pk,
                    changes={"roles": [_jv(before), _jv(_role_keys(client, where))]},
                    meta=_meta(client, role=found.key, tenant=where.slug),
                    tenant_id=where.pk,
                )
            return _info(client, changed=bool(deleted))


def _set_active(iss: str, client_id: str, active: bool, principal: Principal) -> ClientInfo:
    action = "auth.client.enabled" if active else "auth.client.disabled"
    with _acting(principal):
        _require_operator(principal, action)
        with transaction.atomic():
            client = (
                FederatedClient.objects.select_for_update()
                .filter(iss=iss, client_id=client_id)
                .first()
            )
            if client is None:
                raise NotFound("등록되지 않은 클라이언트")
            changed = client.active != active
            if changed:
                client.active = active
                client.save(update_fields=["active"])
                record_change(
                    action,
                    target_type=FederatedClient._meta.label,
                    target_id=client.pk,
                    changes={"active": [not active, active]},
                    meta=_meta(client),
                    global_row=True,
                )
            return _info(client, changed=changed)


def disable_client(iss: str, client_id: str, *, principal: Principal) -> ClientInfo:
    """끈다 — 다음 요청부터 그 토큰은 `unknown_client` 로 거부된다. 이미 꺼져 있으면 그대로.

    전역 행이라 운영자(`system` 주체)만 한다.
    """
    return _set_active(iss, client_id, False, principal)


def enable_client(iss: str, client_id: str, *, principal: Principal) -> ClientInfo:
    """다시 켠다. 역할 배정은 끄는 동안에도 그대로였다. 운영자(`system` 주체)만."""
    return _set_active(iss, client_id, True, principal)


def list_clients(iss: str | None = None) -> Sequence[ClientInfo]:
    """`(iss, client_id)` 순. `iss` 를 주면 그 발급자의 것만."""
    rows = FederatedClient.objects.order_by("iss", "client_id")
    if iss is not None:
        rows = rows.filter(iss=iss)
    return [_info(row) for row in rows]
