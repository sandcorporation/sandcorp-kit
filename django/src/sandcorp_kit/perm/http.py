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
| `POST members/<id>/enable/` | 멤버십 되살리기 | `member.manage` |
| `POST invites/` `{"role"}` | 초대 링크 만들기 → 201(토큰은 이때만) | `member.manage` |
| `DELETE invites/<id>/` | 초대 취소 | `member.manage` |
| `POST invites/peek/` `{"token"}` | 받기 전에 살펴보기 | 로그인만 |
| `POST invites/accept/` `{"token"}` | 받기 | 로그인만 |

토큰은 접근 로그에 남지 않게 경로가 아니라 본문으로 받는다.

스코프는 서비스가 본다 — `auth` 는 로그인(주체)까지만이라, 모르는 키·타입 거부가 스코프 검사보다
먼저다.
"""

from __future__ import annotations

from typing import Annotated, Any

from django.contrib.auth.base_user import AbstractBaseUser
from django.http import HttpRequest, HttpResponse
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
from sandcorp_kit.perm import invites, roles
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


class KitPermInviteIn(KitIn):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"required": ["role"]})

    role: _Text = Field(None, validate_default=True)

    @field_validator("role")
    @classmethod
    def _role(cls, role: object) -> object:
        if not isinstance(role, str):
            raise field_error("required", "role 이 필요하다")
        return role


class KitPermInviteTokenIn(KitIn):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"required": ["token"]})

    # repr=False: 오류 보고의 지역 변수에 토큰이 남지 않게.
    token: _Text = Field(None, validate_default=True, repr=False)

    @field_validator("token")
    @classmethod
    def _token(cls, token: object) -> object:
        if not isinstance(token, str) or not token:
            raise field_error("required", "token 이 필요하다")
        return token


class KitPermInviteCreated(KitOut):
    id: int
    token: str
    role: str
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class KitPermInviteCanceled(KitOut):
    id: int
    canceled_at: str = Field(json_schema_extra={"format": "date-time"})


class KitPermInviteTenant(KitOut):
    name: str


class KitPermInviteRole(KitOut):
    key: str
    name: str


class KitPermInvitePreview(KitOut):
    tenant: KitPermInviteTenant
    invited_by: str | None
    role: KitPermInviteRole
    expires_at: str = Field(json_schema_extra={"format": "date-time"})


class KitPermInviteAccepted(KitOut):
    tenant: str
    membership: int
    joined: bool


def _person(user: AbstractBaseUser | None) -> str | None:
    if user is None:
        return None
    full_name = getattr(user, "get_full_name", None)
    return (str(full_name()) if callable(full_name) else "") or user.get_username()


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

    @routes.post(
        "invites/",
        auth=principal_of,
        throttle=[],
        response={201: KitPermInviteCreated, **errors(400, 401, 403, 404)},
        operation_id="createInvite",
        url_name="kit-perm-invites",
        summary="초대 링크 만들기 — 토큰은 이 응답에만 있다",
        openapi_extra=both,
    )
    def create_invite(
        request: HttpRequest,
        response: HttpResponse,
        payload: JsonBody[KitPermInviteIn] = object_body(),
    ) -> Status[dict[str, object]]:
        created = invites.create_invite(who(request), payload.role)
        response["Cache-Control"] = "no-store"
        return Status(
            201,
            {
                "id": created.invite.pk,
                "token": created.token,
                "role": created.invite.role.key,
                "expires_at": created.invite.expires_at.isoformat(),
            },
        )

    @routes.delete(
        "invites/{int:invite_id}/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermInviteCanceled, **errors(401, 403, 404, 409)},
        operation_id="cancelInvite",
        url_name="kit-perm-invite",
        summary="초대 취소(이미 취소했으면 그대로 성공)",
        openapi_extra=both,
    )
    def cancel_invite(request: HttpRequest, invite_id: int) -> dict[str, object]:
        invite = invites.cancel_invite(who(request), invite_id)
        assert invite.canceled_at is not None
        return {"id": invite.pk, "canceled_at": invite.canceled_at.isoformat()}

    @routes.post(
        "invites/peek/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermInvitePreview, **errors(400, 401, 403, 404, 409)},
        operation_id="peekInvite",
        url_name="kit-perm-invite-peek",
        summary="받기 전에 테넌트 이름과 초대한 사람 보기",
        openapi_extra=headers(REQUEST_ID_HEADER),
    )
    def peek_invite(
        request: HttpRequest, payload: JsonBody[KitPermInviteTokenIn] = object_body()
    ) -> dict[str, object]:
        preview = invites.peek_invite(payload.token)
        return {
            "tenant": {"name": preview.tenant.name},
            "invited_by": _person(preview.invited_by),
            "role": {"key": preview.role.key, "name": preview.role.name},
            "expires_at": preview.expires_at.isoformat(),
        }

    @routes.post(
        "invites/accept/",
        auth=principal_of,
        throttle=[],
        response={200: KitPermInviteAccepted, **errors(400, 401, 403, 404, 409)},
        operation_id="acceptInvite",
        url_name="kit-perm-invite-accept",
        summary="초대 받기 — 이미 active 구성원이면 joined=false",
        openapi_extra=headers(REQUEST_ID_HEADER),
    )
    def accept_invite(
        request: HttpRequest, payload: JsonBody[KitPermInviteTokenIn] = object_body()
    ) -> dict[str, object]:
        accepted = invites.accept_invite(who(request), payload.token)
        return {
            "tenant": accepted.tenant.slug,
            "membership": accepted.membership.pk,
            "joined": accepted.joined,
        }

    return seal(routes)
