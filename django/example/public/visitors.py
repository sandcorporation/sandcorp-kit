"""방문자별 임시 테넌트(시드 복제, 2시간) — 자유 입력이 다른 방문자 화면에 나가지 않게 한다."""

from __future__ import annotations

from datetime import timedelta

from booking.management.commands.demo_seed import seed
from django.core import signing

from public import conf
from public.errors import DemoFull
from public.models import VisitorTenant
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.ids import token_hex
from sandcorp_kit.core.models import Tenant

SALT = "demo-visitor"
NAME = "한빛수학학원(체험)"


def sign(slug: str) -> str:
    return signing.dumps(slug, salt=SALT, compress=False)


def unsign(value: str) -> str | None:
    try:
        return str(signing.loads(value, salt=SALT, max_age=conf.limits().visitor_ttl + 60))
    except signing.BadSignature:
        return None


def active(slug: str) -> VisitorTenant | None:
    """만료 전 방문자 테넌트(아니면 None)."""
    return (
        VisitorTenant.objects.select_related("tenant")
        .filter(tenant__slug=slug, tenant__status=Tenant.Status.ACTIVE, expires_at__gt=now())
        .first()
    )


def create() -> VisitorTenant:
    """시드를 복제한 새 테넌트. 가득 차면 `DemoFull`."""
    limits = conf.limits()
    at = now()
    if VisitorTenant.objects.filter(expires_at__gt=at).count() >= limits.max_visitors:
        raise DemoFull("체험 공간이 가득 찼다 — 잠시 뒤에 다시 시도한다", retry_after=60)
    tenant = seed(f"v{token_hex(8)}", NAME, limits.password, today=conf.seed_day())
    return VisitorTenant.objects.create(
        tenant=tenant, expires_at=at + timedelta(seconds=limits.visitor_ttl), created_at=at
    )
