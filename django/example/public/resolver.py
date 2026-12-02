"""테넌트 해석기 — 서명한 방문자 쿠키가 가리키는 임시 테넌트만 쓴다(`X-Tenant` 는 무시)."""

from __future__ import annotations

from django.http import HttpRequest

from public import conf, visitors
from sandcorp_kit.core.tenancy import TenantCandidate

ATTR = "demo_visitor_slug"


def from_visitor(request: HttpRequest) -> TenantCandidate | None:
    slug = getattr(request, ATTR, None)
    if slug is None:
        cookie = request.COOKIES.get(conf.COOKIE)
        slug = visitors.unsign(cookie) if cookie else None
    if not isinstance(slug, str) or visitors.active(slug) is None:
        return None
    return TenantCandidate("visitor", slug)
