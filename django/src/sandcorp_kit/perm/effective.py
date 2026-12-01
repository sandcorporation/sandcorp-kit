"""실효 스코프(spec/modules/perm.md 「실효 스코프」).

- 세션 주체: 그 멤버십에 배정된 역할 스코프의 합집합(멤버십이 `active` 일 때만).
- 위임(토큰): 토큰 스코프 ∩ 사용자의 현재 역할 스코프 — `delegated_scopes`. 토큰 주체는 K09.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace

from django.db.models import F, Q
from django.http import HttpRequest, HttpResponse

from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scopes import intersect, normalize
from sandcorp_kit.core.tenancy import request_principal, set_request_principal
from sandcorp_kit.perm.models import RoleAssignment


def membership_scopes(membership_id: int) -> frozenset[str]:
    """멤버십의 역할 스코프 합집합. 비활성 멤버십·다른 테넌트의 역할은 빈 몫이다(질의 1회)."""
    rows = RoleAssignment.objects.filter(
        Q(role__tenant__isnull=True) | Q(role__tenant_id=F("membership__tenant_id")),
        membership_id=membership_id,
        membership__status=Membership.Status.ACTIVE,
    ).values_list("role__scopes", flat=True)
    return normalize(scope for scopes in rows for scope in scopes)


def delegated_scopes(token_scopes: Iterable[str], membership_id: int) -> frozenset[str]:
    """사용자 위임 토큰의 실효 스코프. 위임은 권한을 늘리지 못한다."""
    return intersect(token_scopes, membership_scopes(membership_id))


def with_scopes(principal: Principal) -> Principal:
    """세션 주체에 실효 스코프를 채운다. 멤버십이 없으면 빈 집합."""
    if principal.iss != SESSION_ISSUER:
        return principal
    held = principal.membership_id
    return replace(principal, scopes=frozenset() if held is None else membership_scopes(held))


class ScopeMiddleware:
    """요청 주체의 스코프를 역할로 채운다. `TenantMiddleware` **뒤**에 둔다."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        principal = request_principal(request)
        if principal is not None:
            set_request_principal(request, with_scopes(principal))
        return self.get_response(request)
