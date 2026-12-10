"""역할 관리 HTTP(spec/openapi/perm.yaml, `ninja` extra).

`api.add_router("kit/perm/", router(<요청 → 주체>))`.

| 길 | 동작 | 스코프 |
|---|---|---|
| `GET me/` | 요청 주체의 실효 스코프(화면 메뉴용) | 로그인만 |
| `GET roles/` | 보이는 역할 목록 | `role.read` |
| `POST roles/` `{"from", "key", "name"}` | 복제 → 201 | `role.manage` |
| `PATCH roles/<key>/` `{"scopes"?, "name"?}` | 고치기 | `role.manage` |
| `PUT·DELETE members/<id>/roles/<key>/` | 배정·해제 | `member.manage` |
| `POST members/<id>/disable/` | 멤버십 비활성 | `member.manage` |

스코프는 서비스가 본다 — `auth` 는 로그인(주체)까지만이라, 모르는 키·타입 거부가 스코프 검사보다
먼저다.
"""

from __future__ import annotations

from typing import Annotated, Any

from django.http import HttpRequest
from ninja import Router
from ninja.responses import Status
from pydantic import ConfigDict, Field, ValidationInfo, WithJsonSchema, field_validator

from sandcorp_kit.core.api import (
    REQUEST_ID_HEADER,
    TENANT_HEADER,
    JsonBody,
    KitIn,
    KitOut,
    PrincipalOf,
    errors,
    field_error,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm import roles
from sandcorp_kit.perm.models import Role

# 서비스가 검사하는 칸은 날 값을 넘긴다(오류 code·검사 순서가 서비스 것 그대로) — 타입은 문서용.
_Text = Annotated[Any, WithJsonSchema({"type": "string"})]
_Texts = Annotated[Any, WithJsonSchema({"type": "array", "items": {"type": "string"}})]


class KitPermRoleCloneIn(KitIn):
    # `from`·`key` 는 없을 때도 `fields.key` 하나로 거부한다 — 필수는 문서에 따로 적는다.
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"required": ["from", "key", "name"]}
    )

    from_: _Text = Field(None, alias="from")
    key: _Text = Field(None, validate_default=True)
    name: _Text = None

    @field_validator("key")
    @classmethod
    def _source_and_key(cls, key: object, info: ValidationInfo) -> object:
        if not isinstance(key, str) or not isinstance(info.data.get("from_"), str):
            raise field_error("required", "from·key 가 필요하다")
        return key


class KitPermRolePatchIn(KitIn):
    model_config = ConfigDict(extra="forbid")

    scopes: _Texts = None
    name: _Text = None

    @field_validator("scopes")
    @classmethod
    def _array(cls, scopes: object) -> object:
        if scopes is not None and not isinstance(scopes, list):
            raise field_error("invalid_scope", "scopes 는 배열이다")
        return scopes


class KitPermMe(KitOut):
    tenant: str | None
    scopes: list[str]


class KitPermRole(KitOut):
    key: str
    name: str
    scopes: list[str]
    system: bool
    global_: bool = Field(alias="global")


class KitPermRoles(KitOut):
    items: list[KitPermRole]


class KitPermMemberRoles(KitOut):
    membership: int
    roles: list[str]


class KitPermMembership(KitOut):
    membership: int
    status: str


def role_json(role: Role) -> dict[str, object]:
    return {
        "key": role.key,
        "name": role.name,
        "scopes": sorted(role.scopes),
        "system": role.system,
        "global": role.is_global,
    }


def router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-perm")
    both = headers(TENANT_HEADER, REQUEST_ID_HEADER)

    def who(request: HttpRequest) -> Principal:
        return request.auth  # type: ignore[attr-defined, no-any-return]  # `auth` 결과

    @routes.get(
        "me/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermMe, **errors(401)},
        operation_id="myScopes",
        url_name="kit-perm-me",
        summary="요청 주체의 실효 스코프 — 화면 메뉴를 고를 때 쓴다",
        openapi_extra=headers(TENANT_HEADER),
    )
    def me(request: HttpRequest) -> dict[str, object]:
        # 화면이 메뉴를 고를 때 쓴다 — 서버 검사를 대신하지 않는다(각 길이 다시 검사).
        principal = who(request)
        return {"tenant": principal.tenant_id, "scopes": sorted(principal.scopes)}

    @routes.get(
        "roles/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermRoles, **errors(401, 403)},
        operation_id="listRoles",
        url_name="kit-perm-roles",
        summary="문맥 테넌트에서 보이는 역할(전역 + 그 테넌트)",
        by_alias=True,
        openapi_extra=both,
    )
    def list_roles(request: HttpRequest) -> dict[str, object]:
        return {"items": [role_json(r) for r in roles.list_roles(who(request))]}

    @routes.post(
        "roles/",
        auth=principal_of,
        throttle=[],
        response={201: KitPermRole, **errors(400, 401, 403, 404)},
        operation_id="cloneRole",
        url_name="kit-perm-roles",
        summary="역할 복제 — 테넌트 역할을 만든다",
        by_alias=True,
        openapi_extra=both,
    )
    def clone_role(
        request: HttpRequest, payload: JsonBody[KitPermRoleCloneIn] = object_body()
    ) -> Status[dict[str, object]]:
        role = roles.clone_role(who(request), payload.from_, payload.key, payload.name)
        return Status(201, role_json(role))

    @routes.patch(
        "roles/{key}/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermRole, **errors(400, 401, 403, 404)},
        operation_id="updateRole",
        url_name="kit-perm-role",
        summary="테넌트 역할 고치기",
        by_alias=True,
        openapi_extra=both,
    )
    def update_role(
        request: HttpRequest, key: str, payload: JsonBody[KitPermRolePatchIn] = object_body()
    ) -> dict[str, object]:
        role = roles.update_role(who(request), key, scopes=payload.scopes, name=payload.name)
        return role_json(role)

    member_role = "members/{int:membership_id}/roles/{key}/"

    @routes.put(
        member_role,
        auth=principal_of,
        throttle=[],
        response={200: KitPermMemberRoles, **errors(401, 403, 404)},
        operation_id="assignRole",
        url_name="kit-perm-member-role",
        summary="멤버에게 역할 배정(이미 있으면 그대로 성공)",
        openapi_extra=both,
    )
    def assign_role(request: HttpRequest, membership_id: int, key: str) -> dict[str, object]:
        keys = roles.assign_role(who(request), membership_id, key)
        return {"membership": membership_id, "roles": keys}

    @routes.delete(
        member_role,
        auth=principal_of,
        throttle=[],
        response={200: KitPermMemberRoles, **errors(401, 403, 404)},
        operation_id="unassignRole",
        url_name="kit-perm-member-role",
        summary="멤버의 역할 해제(없으면 그대로 성공)",
        openapi_extra=both,
    )
    def unassign_role(request: HttpRequest, membership_id: int, key: str) -> dict[str, object]:
        keys = roles.unassign_role(who(request), membership_id, key)
        return {"membership": membership_id, "roles": keys}

    @routes.post(
        "members/{int:membership_id}/disable/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermMembership, **errors(401, 403, 404)},
        operation_id="disableMembership",
        url_name="kit-perm-member-disable",
        summary="멤버십 비활성",
        openapi_extra=both,
    )
    def disable_member(request: HttpRequest, membership_id: int) -> dict[str, object]:
        membership = roles.disable_membership(who(request), membership_id)
        return {"membership": membership.pk, "status": membership.status}

    @routes.post(
        "members/{int:membership_id}/enable/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermMembership, **errors(401, 403, 404)},
        operation_id="enableMembership",
        url_name="kit-perm-member-enable",
        summary="멤버십 되살리기",
        openapi_extra=both,
    )
    def enable_member(request: HttpRequest, membership_id: int) -> dict[str, object]:
        membership = roles.enable_membership(who(request), membership_id)
        return {"membership": membership.pk, "status": membership.status}

    return seal(routes)
