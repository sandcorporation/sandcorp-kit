"""역할 관리 HTTP(spec/openapi/perm.yaml) — `path("kit/perm/", include(perm_urls(<요청 → 주체>)))`.

| 길 | 동작 | 스코프 |
|---|---|---|
| `GET me/` | 요청 주체의 실효 스코프(화면 메뉴용) | 로그인만 |
| `GET roles/` | 보이는 역할 목록 | `role.read` |
| `POST roles/` `{"from", "key", "name"}` | 복제 → 201 | `role.manage` |
| `PATCH roles/<key>/` `{"scopes"?, "name"?}` | 고치기 | `role.manage` |
| `PUT·DELETE members/<id>/roles/<key>/` | 배정·해제 | `member.manage` |
| `POST members/<id>/disable/` | 멤버십 비활성 | `member.manage` |
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_http_methods, require_POST

from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm import roles
from sandcorp_kit.perm.models import Role

PrincipalOf = Callable[[HttpRequest], Principal]


def role_json(role: Role) -> dict[str, object]:
    return {
        "key": role.key,
        "name": role.name,
        "scopes": sorted(role.scopes),
        "system": role.system,
        "global": role.is_global,
    }


def _body(request: HttpRequest, allowed: set[str]) -> Mapping[str, object]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    if unknown := body.keys() - allowed:
        raise InvalidArgs("모르는 키가 있다", fields={k: ["not_allowed"] for k in unknown})
    return body


def _json(data: Mapping[str, object], status: int = 200) -> JsonResponse:
    return JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})


def perm_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_http_methods(["GET"])
    def me(request: HttpRequest) -> JsonResponse:
        # 화면이 메뉴를 고를 때 쓴다 — 서버 검사를 대신하지 않는다(각 길이 다시 검사).
        principal = principal_of(request)
        return _json({"tenant": principal.tenant_id, "scopes": sorted(principal.scopes)})

    @require_http_methods(["GET", "POST"])
    def role_list(request: HttpRequest) -> JsonResponse:
        principal = principal_of(request)
        if request.method == "GET":
            return _json({"items": [role_json(r) for r in roles.list_roles(principal)]})
        body = _body(request, {"from", "key", "name"})
        source, key = body.get("from"), body.get("key")
        if not isinstance(source, str) or not isinstance(key, str):
            raise InvalidArgs("from·key 가 필요하다", fields={"key": ["required"]})
        role = roles.clone_role(principal, source, key, body.get("name"))
        return _json(role_json(role), status=201)

    @require_http_methods(["PATCH"])
    def role_detail(request: HttpRequest, key: str) -> JsonResponse:
        principal = principal_of(request)
        body = _body(request, {"scopes", "name"})
        scopes = body.get("scopes")
        if scopes is not None and not isinstance(scopes, list):
            raise InvalidArgs("scopes 는 배열이다", fields={"scopes": ["invalid_scope"]})
        role = roles.update_role(principal, key, scopes=scopes, name=body.get("name"))
        return _json(role_json(role))

    @require_http_methods(["PUT", "DELETE"])
    def member_role(request: HttpRequest, membership_id: int, key: str) -> JsonResponse:
        principal = principal_of(request)
        change = roles.assign_role if request.method == "PUT" else roles.unassign_role
        keys = change(principal, membership_id, key)
        return _json({"membership": membership_id, "roles": keys})

    @require_POST
    def member_disable(request: HttpRequest, membership_id: int) -> JsonResponse:
        membership = roles.disable_membership(principal_of(request), membership_id)
        return _json({"membership": membership.pk, "status": membership.status})

    return [
        path("me/", me, name="kit-perm-me"),
        path("roles/", role_list, name="kit-perm-roles"),
        path("roles/<str:key>/", role_detail, name="kit-perm-role"),
        path(
            "members/<int:membership_id>/roles/<str:key>/", member_role, name="kit-perm-member-role"
        ),
        path(
            "members/<int:membership_id>/disable/", member_disable, name="kit-perm-member-disable"
        ),
    ]
