"""자원 서버의 서비스 클라이언트 관리(spec/modules/auth.md 「서비스 클라이언트 관리」).

바깥 발급자의 `client_credentials` 토큰(`sub` = `client_id`)은 `FederatedClient(iss, client_id)` 가
켜져 있고 그 테넌트의 `ClientRoleAssignment` 역할이 스코프를 줄 때만 통한다. 이 모듈이 그 행을
만들고 고치는 **유일한 입구**다 — `kit_clients federated …` 명령도 앱 코드도 여기를 부른다.

- 등록 `register_client`: 클라이언트가 없으면 만들고 역할을 배정한다. 같은 호출은 멱등.
- 해제 `remove_role`, 끄기·켜기 `disable_client`·`enable_client`, 목록 `list_clients`.
- `iss` 는 `TRUSTED_ISSUERS` 에 있는 것만 등록한다(`trusted_issuers()` 재사용). 역할은 그 테넌트에
  보이는 `kit_perm.Role`(전역 + 그 테넌트) 만 받는다. 둘 다 틀리면 `InvalidArgs`(400).
- 바뀐 것마다 변경 기록(`auth.client.*`)을 남긴다 — 행위자는 감사 문맥의 주체(명령은 `system`).
  `iss`·`client_id`·`role`·테넌트만 담고 토큰·비밀은 다루지 않는다. 바뀐 것이 없으면 기록도 없다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from django.db import transaction

from sandcorp_kit.audit.record import JSONValue, record_change
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient
from sandcorp_kit.auth.tokens import trusted_issuers
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.perm.models import Role
from sandcorp_kit.perm.roles import visible_roles_by_key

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


def _info(client: FederatedClient) -> ClientInfo:
    rows = ClientRoleAssignment.objects.filter(client=client).select_related("tenant", "role")
    roles = sorted(ClientRole(row.tenant.slug, row.role.key) for row in rows)
    return ClientInfo(client.iss, client.client_id, client.name, client.active, tuple(roles))


@transaction.atomic
def register_client(
    iss: str, client_id: str, role: str, *, tenant: Tenant | None = None, name: str = ""
) -> ClientInfo:
    """클라이언트가 없으면 만들고(켜진 채) `tenant`(없으면 문맥 테넌트)에 역할을 배정한다."""
    _check_issuer(iss)
    if not client_id or client_id != client_id.strip():
        raise InvalidArgs("client_id 가 비었거나 앞뒤에 공백이 있다")
    where = tenant if tenant is not None else current_tenant()
    found = _find_role(where, role)
    client, created = FederatedClient.objects.get_or_create(
        iss=iss, client_id=client_id, defaults={"name": name}
    )
    if created:
        record_change(
            "auth.client.registered",
            target_type=FederatedClient._meta.label,
            target_id=client.pk,
            changes={"active": [None, True]},
            meta=_meta(client),
        )
    _, assigned = ClientRoleAssignment.objects.get_or_create(
        client=client, tenant=where, role=found, defaults={"granted_at": now()}
    )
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
    return _info(client)


@transaction.atomic
def remove_role(iss: str, client_id: str, role: str, *, tenant: Tenant | None = None) -> ClientInfo:
    """역할 배정을 푼다. 배정이 없으면 그대로. 클라이언트 행은 남는다(끄기는 `disable_client`)."""
    client = _find_client(iss, client_id)
    where = tenant if tenant is not None else current_tenant()
    found = _find_role(where, role)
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
    return _info(client)


def _set_active(iss: str, client_id: str, active: bool) -> ClientInfo:
    with transaction.atomic():
        client = (
            FederatedClient.objects.select_for_update().filter(iss=iss, client_id=client_id).first()
        )
        if client is None:
            raise NotFound("등록되지 않은 클라이언트")
        if client.active != active:
            client.active = active
            client.save(update_fields=["active"])
            record_change(
                "auth.client.enabled" if active else "auth.client.disabled",
                target_type=FederatedClient._meta.label,
                target_id=client.pk,
                changes={"active": [not active, active]},
                meta=_meta(client),
            )
        return _info(client)


def disable_client(iss: str, client_id: str) -> ClientInfo:
    """끈다 — 다음 요청부터 그 토큰은 `unknown_client` 로 거부된다. 이미 꺼져 있으면 그대로."""
    return _set_active(iss, client_id, False)


def enable_client(iss: str, client_id: str) -> ClientInfo:
    """다시 켠다. 역할 배정은 끄는 동안에도 그대로였다."""
    return _set_active(iss, client_id, True)


def list_clients(iss: str | None = None) -> Sequence[ClientInfo]:
    """`(iss, client_id)` 순. `iss` 를 주면 그 발급자의 것만."""
    rows = FederatedClient.objects.order_by("iss", "client_id")
    if iss is not None:
        rows = rows.filter(iss=iss)
    return [_info(row) for row in rows]
