"""운영 설정 HTTP — `path("kit/ops/", include(ops_urls(<요청 → 주체>)))`.

| 길 | 동작 |
|---|---|
| `GET settings` | `core.ops.list_settings` — 요청 테넌트의 값·출처. `read_scope` 없으면 숨김 |
| `PATCH settings` `{"values": {이름: 값}, "reason", "tenant"?}` | `core.ops.update_ops_settings` |

`tenant` 를 빼면 요청의 테넌트 문맥, slug 를 주면 그 테넌트, `null` 이면 전역 값이다. 판정(쓰기
행렬)은 서비스 함수가 한다 — 이 뷰는 본문만 읽는다.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from django.apps import apps
from django.http import HttpRequest, JsonResponse
from django.urls import URLPattern, path
from django.views.decorators.http import require_http_methods

from sandcorp_kit.core import ops
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

PrincipalOf = Callable[[HttpRequest], Principal]
_KEYS = frozenset({"values", "reason", "tenant"})


def _body(request: HttpRequest) -> dict[str, object]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    if unknown := body.keys() - _KEYS:
        raise InvalidArgs("모르는 키가 있다", fields={k: ["not_allowed"] for k in unknown})
    return body


def _tenant(body: dict[str, object]) -> Tenant | None:
    if "tenant" not in body:
        return current_tenant()
    slug = body["tenant"]
    if slug is None:
        return None
    if not isinstance(slug, str):
        raise InvalidArgs("tenant 는 slug 다", fields={"tenant": ["invalid"]})
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None:
        raise NotFound("테넌트가 없다")
    return tenant


def _reader(principal: Principal) -> Callable[[str], bool]:
    """`read_scope` 판정. perm 이 없으면 판정할 수 없으니 숨긴다."""
    if not apps.is_installed("sandcorp_kit.perm"):
        return lambda scope: False
    from sandcorp_kit.perm.check import check

    return lambda scope: bool(check(principal, scope))


def _read(principal: Principal) -> JsonResponse:
    tenant = current_tenant_or_none()
    if tenant is not None and principal.tenant_id not in (None, tenant.pk):
        raise NotFound("테넌트가 없다")
    return JsonResponse(
        {
            "tenant": None if tenant is None else tenant.slug,
            "settings": ops.list_settings(tenant, can_read=_reader(principal)),
        },
        json_dumps_params={"ensure_ascii": False},
    )


def ops_urls(principal_of: PrincipalOf) -> list[URLPattern]:
    @require_http_methods(["GET", "PATCH"])
    def settings(request: HttpRequest) -> JsonResponse:
        principal = principal_of(request)
        if request.method == "GET":
            return _read(principal)
        body = _body(request)
        values, reason = body.get("values"), body.get("reason", "")
        if not isinstance(values, dict) or not values:
            raise InvalidArgs("values 객체가 필요하다", fields={"values": ["required"]})
        if not isinstance(reason, str):
            raise InvalidArgs("reason 은 글이다", fields={"reason": ["invalid"]})
        tenant = _tenant(body)
        row = ops.update_ops_settings(principal, values, tenant=tenant, reason=reason)
        written = {name: row.values.get(name) for name in sorted(values)}
        return JsonResponse(
            {
                "tenant": None if tenant is None else tenant.slug,
                "version": row.version,
                "values": written,
            },
            json_dumps_params={"ensure_ascii": False},
        )

    return [path("settings", settings, name="kit-ops-settings")]
