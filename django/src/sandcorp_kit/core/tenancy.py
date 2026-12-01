"""요청의 테넌트 문맥 해석(spec/modules/core.md 「테넌트 문맥」).

다중 모드에서는 해석기(`TENANT_RESOLVERS`)가 낸 후보를 **모두** 모은다. 값이 둘 이상이면
`tenant_mismatch`(먼저 잡힌 것을 쓰지 않는다). 후보 값은 테넌트 `slug` 다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, cast

from django.http import HttpRequest
from django.utils.module_loading import import_string

from sandcorp_kit.core.conf import tenancy, tenant_domain, tenant_resolvers
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import TenantForbidden, TenantMismatch
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal

TENANT_HEADER = "X-Tenant"
TOKEN_CLAIM = "tenant"
# 인증 층(K05~)이 검증한 토큰 claim 을 이 속성에 둔다.
TOKEN_CLAIMS_ATTR = "kit_token_claims"
_PRINCIPAL_ATTR = "kit_principal"
# 인증 층(K09)이 검증한 토큰의 주체를 만드는 함수(인자 없음)를 이 속성에 둔다.
# 문맥 테넌트가 정해진 뒤 `session_principal` 이 부른다.
TOKEN_PRINCIPAL_ATTR = "kit_token_principal"

Source = Literal["token", "header", "subdomain"] | str


@dataclass(frozen=True, slots=True)
class TenantCandidate:
    source: Source
    slug: str


Resolver = Callable[[HttpRequest], TenantCandidate | None]


def from_token_claim(request: HttpRequest) -> TenantCandidate | None:
    claims = cast(Mapping[str, object] | None, getattr(request, TOKEN_CLAIMS_ATTR, None))
    value = claims.get(TOKEN_CLAIM) if claims else None
    return TenantCandidate("token", value) if isinstance(value, str) and value else None


def from_header(request: HttpRequest) -> TenantCandidate | None:
    value = request.headers.get(TENANT_HEADER, "").strip()
    return TenantCandidate("header", value) if value else None


def from_subdomain(request: HttpRequest) -> TenantCandidate | None:
    domain = tenant_domain()
    if domain is None:
        return None
    host = request.get_host().rsplit(":", 1)[0].lower()
    label, _, rest = host.partition(".")
    return TenantCandidate("subdomain", label) if rest == domain and label else None


def candidates(request: HttpRequest) -> list[TenantCandidate]:
    found = []
    for path in tenant_resolvers():
        resolver = cast(Resolver, import_string(path))
        candidate = resolver(request)
        if candidate is not None:
            found.append(candidate)
    return found


def resolve_tenant(request: HttpRequest) -> Tenant | None:
    """다중 모드 요청의 테넌트. 후보가 없으면 None. 단일 모드에서는 부르지 않는다."""
    found = candidates(request)
    slugs = {c.slug for c in found}
    if len(slugs) > 1:
        sources = ", ".join(f"{c.source}={c.slug}" for c in found)
        raise TenantMismatch(f"테넌트 후보가 서로 다르다: {sources}")
    if not slugs:
        return None
    tenant = Tenant.objects.filter(slug=slugs.pop()).first()
    if tenant is None or tenant.status != Tenant.Status.ACTIVE:
        raise TenantForbidden("테넌트를 쓸 수 없다")
    return tenant


def session_principal(request: HttpRequest) -> Principal | None:
    """세션 사용자의 주체. 문맥 테넌트에서 멤버십을 확인한다.

    다중: `active` 멤버십이 있어야 한다. 단일: 멤버십이 없어도 되지만 있으면 `active` 여야 한다.
    다중에서 문맥 테넌트가 없으면 테넌트 없는 주체를 낸다(테넌트 행을 읽으면 `tenant_required`).
    """
    token_principal = cast(
        Callable[[], Principal] | None, getattr(request, TOKEN_PRINCIPAL_ATTR, None)
    )
    if token_principal is not None:
        return token_principal()
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    tenant = current_tenant_or_none()
    if tenant is None:
        return Principal(
            iss=SESSION_ISSUER,
            sub=str(user.pk),
            kind="user",
            via="web",
            user_id=str(user.pk),
            display=user.get_username(),
        )
    membership = Membership.objects.filter(tenant=tenant, user_id=user.pk).first()
    if membership is not None and membership.status != Membership.Status.ACTIVE:
        raise TenantForbidden("멤버십이 활성 상태가 아니다")
    if membership is None and tenancy() == "multi":
        raise TenantForbidden("이 테넌트의 멤버십이 없다")
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(user.pk),
        kind="user",
        via="web",
        user_id=str(user.pk),
        tenant_id=tenant.pk,
        membership_id=None if membership is None else membership.pk,
        display=user.get_username(),
    )


def request_principal(request: HttpRequest) -> Principal | None:
    return cast(Principal | None, getattr(request, _PRINCIPAL_ATTR, None))


def set_request_principal(request: HttpRequest, principal: Principal | None) -> None:
    setattr(request, _PRINCIPAL_ATTR, principal)
