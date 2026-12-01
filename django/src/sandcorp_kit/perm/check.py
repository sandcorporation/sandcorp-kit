"""허가 판단 — `check`·`require`·`@require_scope`(spec/modules/perm.md 「판단」).

판단 순서는 역할(실효 스코프) → 스코프 → 객체 규칙(`perm.rules`) → 테넌트. `check` 는 판단만 하고
기록하지 않는다(화면의 버튼 표시 등). 막는 쪽은 `require`·`@require_scope` 이며 거부마다
보안 기록 1건을 남긴다(업무 롤백과 무관).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Concatenate, Final, Literal, ParamSpec, TypeVar

from django.db import models
from django.http import HttpRequest
from django.http.response import HttpResponseBase

from sandcorp_kit.audit.security import deny
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Unauthenticated
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope, is_scope
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.perm.rules import rules_for

DeniedReason = Literal["tenant", "scope", "rule"]


@dataclass(frozen=True, slots=True)
class Allowed:
    def __bool__(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class Denied:
    reason: DeniedReason

    def __bool__(self) -> bool:
        return False


ALLOWED: Final = Allowed()


def check(principal: Principal, scope: str, obj: models.Model | None = None) -> Allowed | Denied:
    """`principal` 이 `obj`(없으면 자원 전체)에 `scope` 를 할 수 있나."""
    if not has_scope(principal.scopes, scope):
        return Denied("scope")
    if obj is not None and not all(r.test(principal, obj) for r in rules_for(scope, type(obj))):
        return Denied("rule")
    tenant_id = getattr(obj, "tenant_id", None)
    if tenant_id is not None and tenant_id != principal.tenant_id:
        return Denied("tenant")
    return ALLOWED


def filter[M: models.Model](
    principal: Principal, scope: str, qs: models.QuerySet[M]
) -> models.QuerySet[M]:
    """`check(principal, scope, obj)` 이 허가하는 행만 남긴 쿼리셋(같은 순서의 판단).

    스코프가 없으면 빈 쿼리셋, 객체 규칙의 쿼리 필터를 모두 걸고, 모델에 `tenant` 가 있으면
    주체의 테넌트 행만. 기록하지 않는다(목록에서 안 보이는 것은 거부가 아니다).
    """
    if not has_scope(principal.scopes, scope):
        return qs.none()
    for found in rules_for(scope, qs.model):
        qs = found.filter(principal, qs)
    if any(f.name == "tenant" for f in qs.model._meta.concrete_fields):
        qs = qs.filter(tenant_id=principal.tenant_id)
    return qs


def require(principal: Principal, scope: str, obj: models.Model | None = None) -> None:
    """거부면 보안 기록(action=`scope`, reason=거부 까닭)을 남기고 403 `insufficient_scope`.

    역할은 테넌트마다라 테넌트 없는 주체는 판단 전에 문맥 테넌트를 요구한다
    (다중 모드에서 문맥이 없으면 400 `tenant_required`).
    """
    if principal.tenant_id is None:
        current_tenant()
    decision = check(principal, scope, obj)
    if isinstance(decision, Denied):
        raise deny(scope, target=obj, reason=decision.reason)


def current_principal(request: HttpRequest) -> Principal:
    """요청 주체(실효 스코프가 채워진). 없으면 401 `unauthenticated`."""
    principal = request_principal(request)
    if principal is None:
        raise Unauthenticated("로그인이 필요하다")
    return principal


_P = ParamSpec("_P")
_R = TypeVar("_R", bound=HttpResponseBase)
View = Callable[Concatenate[HttpRequest, _P], _R]


def require_scope(scope: str) -> Callable[[View[_P, _R]], View[_P, _R]]:
    """뷰 데코레이터. 로그인이 없으면 401, 스코프가 없으면 403 과 보안 기록."""
    if not is_scope(scope):
        raise ValueError(f"구체 스코프가 아니다: {scope!r}")

    def decorate(view: View[_P, _R]) -> View[_P, _R]:
        @wraps(view)
        def guarded(request: HttpRequest, /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
            require(current_principal(request), scope)
            return view(request, *args, **kwargs)

        return guarded

    return decorate
