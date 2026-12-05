"""테넌트 행의 명시적 조회·대량 변경 길. `tools/check_tenancy.py` 가 다른 길을 막는다."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, cast

from django.db import models

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import CrossTenantReference
from sandcorp_kit.core.models import (
    TenantScoped,
    check_reference_ids,
    check_references,
    tenant_foreign_keys,
)

_TENANT_NAMES = frozenset({"tenant", "tenant_id"})


def get_scoped[S: TenantScoped](model: type[S], pk: object, *, lock: bool = False) -> S:
    """문맥 테넌트의 행 하나. 다른 테넌트 id 면 `model.DoesNotExist`(없는 것과 같다).

    `lock=True` 면 잠금 읽기(`FOR UPDATE`) — 스냅숏이 아니라 커밋된 최신 행을 읽는다."""
    tenant = current_tenant()
    manager = model._default_manager
    queryset = manager.select_for_update() if lock else manager.all()
    row = queryset.get(pk=pk, tenant_id=tenant.pk)  # check_tenancy: allow — get_scoped 본체
    return cast(S, row)


# Any: QuerySet.update() 가 받는 값(필드 값·행·식)을 그대로 받는다.
def scoped_update[S: TenantScoped](queryset: models.QuerySet[S], **values: Any) -> int:
    """`QuerySet.update` 의 테넌트 판. FK 값은 같은 테넌트 행만, 테넌트 자체는 바꿀 수 없다."""
    model = queryset.model
    tenant = current_tenant()
    if _TENANT_NAMES & values.keys():
        raise CrossTenantReference("tenant: 테넌트는 바꿀 수 없다")
    by_name: dict[str, models.ForeignKey[Any, Any]] = {}
    for fk in tenant_foreign_keys(model):
        by_name[fk.name] = by_name[fk.attname] = fk
    for key, value in values.items():
        ref = by_name.get(key)
        if ref is None:
            continue
        if isinstance(value, models.Model):
            value = value.pk
        elif value is not None and not isinstance(value, (int, str)):
            raise CrossTenantReference(f"{key}: 식 값은 테넌트를 검사할 수 없다")
        check_reference_ids(ref, tenant.pk, [] if value is None else [value])
    scoped = queryset.filter(tenant_id=tenant.pk)
    return scoped.update(**values)  # check_tenancy: allow — 위에서 FK 를 검사했다


def update_rows(queryset: models.QuerySet[Any], **values: Any) -> int:  # Any: 모델마다 다름
    """`update` — 테넌트 행이면 `scoped_update`, 아니면 그대로. 테넌트 행이냐의 갈래는 이 한 곳에만
    둔다(임대·전이표처럼 두 종류 모델에 쓰는 공용 도구가 각자 가르지 않는다)."""
    if issubclass(queryset.model, TenantScoped):
        return scoped_update(queryset, **values)
    return queryset.update(**values)  # check_tenancy: allow — 테넌트 아닌 모델만(위 갈래)


def scoped_bulk_update[S: TenantScoped](
    model: type[S], objs: Sequence[S], fields: Iterable[str], batch_size: int | None = None
) -> int:
    """`bulk_update` 의 테넌트 판. 모든 행이 문맥 테넌트 것이고 FK 대상도 같은 테넌트여야 한다."""
    fields = list(fields)
    tenant = current_tenant()
    if _TENANT_NAMES & set(fields):
        raise CrossTenantReference("tenant: 테넌트는 바꿀 수 없다")
    pks = {o.pk for o in objs}
    if None in pks or any(o.tenant_id != tenant.pk for o in objs):
        raise CrossTenantReference("tenant: 문맥 테넌트의 저장된 행만 고칠 수 있다")
    base = model._base_manager  # check_tenancy: allow — 행의 실제 테넌트를 비교한다
    if base.filter(pk__in=pks, tenant_id=tenant.pk).count() != len(pks):
        raise CrossTenantReference("pk: 다른 테넌트의 행을 고칠 수 없다")
    check_references(model, tenant.pk, objs, fields)
    manager = model._default_manager
    return manager.bulk_update(objs, fields, batch_size)  # check_tenancy: allow — 위 검사 뒤


def scoped_bulk_create[S: TenantScoped](
    model: type[S],
    objs: Sequence[S],
    batch_size: int | None = None,
    *,
    ignore_conflicts: bool = False,
) -> list[S]:
    """`bulk_create` 의 테넌트 판. 테넌트가 비었으면 문맥 테넌트로 채운다.

    `ignore_conflicts` 는 유일 충돌을 무시한다(이미 있으면 만들지 않는다)."""
    tenant = current_tenant()
    for obj in objs:
        if obj.tenant_id is None:
            obj.tenant = tenant
        elif obj.tenant_id != tenant.pk:
            raise CrossTenantReference("tenant: 문맥 테넌트와 다른 테넌트로 만들 수 없다")
    check_references(model, tenant.pk, objs)
    manager = model._default_manager
    created = manager.bulk_create(  # check_tenancy: allow — 위 검사 뒤
        objs, batch_size=batch_size, ignore_conflicts=ignore_conflicts
    )
    return cast(list[S], created)
