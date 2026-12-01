"""테넌트 문맥 — `current_tenant()` / `with_tenant(t)`.

- 다중(`TENANCY=multi`): 문맥이 없으면 `NoTenantContext`.
- 단일(`TENANCY=single`): 문맥이 없으면 기본 테넌트(slug `default`, 없으면 만든다).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.errors import NoTenantContext

if TYPE_CHECKING:
    from sandcorp_kit.core.models import Tenant

DEFAULT_TENANT_SLUG = "default"


@dataclass(slots=True)
class _Slot:
    tenant: Tenant | None  # None 이면 처음 읽을 때 기본 테넌트로 정한다(단일 모드 요청).


_current: ContextVar[_Slot | None] = ContextVar("sandcorp_kit_tenant", default=None)


def default_tenant() -> Tenant:
    from sandcorp_kit.core.models import Tenant

    tenant, _ = Tenant.objects.get_or_create(
        slug=DEFAULT_TENANT_SLUG, defaults={"name": DEFAULT_TENANT_SLUG}
    )
    return tenant


def current_tenant() -> Tenant:
    slot = _current.get()
    if slot is not None:
        if slot.tenant is None:
            slot.tenant = default_tenant()
        return slot.tenant
    if tenancy() == "single":
        return default_tenant()
    raise NoTenantContext("테넌트 문맥이 없다 — with_tenant() 안에서 부른다")


def current_tenant_or_none() -> Tenant | None:
    try:
        return current_tenant()
    except NoTenantContext:
        return None


@contextmanager
def with_tenant(tenant: Tenant) -> Iterator[Tenant]:
    token = _current.set(_Slot(tenant))
    try:
        yield tenant
    finally:
        _current.reset(token)


@contextmanager
def with_default_tenant() -> Iterator[None]:
    """단일 모드 요청용. 기본 테넌트를 처음 쓸 때 한 번만 읽는다(DB 를 안 쓰는 요청은 0회)."""
    token = _current.set(_Slot(None))
    try:
        yield
    finally:
        _current.reset(token)
