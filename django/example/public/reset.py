"""매일 초기화(K33 ②) — 방문자 테넌트와 시드 테넌트의 데이터를 지우고 시드를 다시 깐다.

명세의 「시드 스냅숏으로 되돌림」은 스냅숏 복원이 아니라 **재시드**로 한다(PR 「명세와 다름」).
테넌트 칸이 있는 모든 표의 행(+그 행을 가리키는 표의 행)을 FK 의존 순서로 지우고,
저장소 파일은 어댑터에서 먼저 지운다. 작업 기록(`kit_jobs`)의 전역 행은 건드리지 않는다.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from booking.management.commands.demo_seed import TENANT_NAME, TENANT_SLUG, seed
from django.apps import apps
from django.contrib.sessions.models import Session
from django.db import connection, models, transaction
from django.db.models import Q

from public import conf
from public.models import Counter, VisitorTenant
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.storage import service
from sandcorp_kit.storage.models import StoredFile

log = logging.getLogger("public.reset")
Model = type[models.Model]


def next_reset(at: datetime) -> datetime:
    """`at` 다음의 04:00 KST."""
    kst = at.astimezone(ZoneInfo(conf.RESET_TZ))
    nxt = kst.replace(hour=4, minute=0, second=0, microsecond=0)
    return nxt if nxt > kst else nxt + timedelta(days=1)


def _tenant_field(model: Model) -> bool:
    try:
        field = model._meta.get_field("tenant")
    except Exception:
        return False
    return bool(field.is_relation and field.related_model is Tenant)


def _fks(model: Model) -> Iterable[models.Field]:  # type: ignore[type-arg]
    for field in model._meta.concrete_fields:
        if (field.is_relation and field.many_to_one) or field.one_to_one:
            yield field


def _wiped() -> list[Model]:
    """지울 표 — 테넌트 칸이 있는 표, 그리고 그 표를 가리키는 표(고정점)."""
    every = [m for m in apps.get_models(include_auto_created=True) if m._meta.managed]
    wiped = {m for m in every if _tenant_field(m) and m is not Tenant}
    changed = True
    while changed:
        changed = False
        for model in every:
            if model in wiped or model is Tenant:
                continue
            if any(f.related_model in wiped for f in _fks(model)):
                wiped.add(model)
                changed = True
    return _order(wiped)


def _order(wiped: set[Model]) -> list[Model]:
    """참조하는 표가 참조되는 표보다 먼저(Kahn)."""
    before: dict[Model, set[Model]] = {m: set() for m in wiped}
    for model in wiped:
        for field in _fks(model):
            target = field.related_model
            if target in wiped and target is not model:
                before[target].add(model)  # target 은 model 뒤
    ordered: list[Model] = []
    ready = sorted((m for m, deps in before.items() if not deps), key=str)
    while ready:
        model = ready.pop(0)
        ordered.append(model)
        for other, deps in before.items():
            if model in deps:
                deps.discard(model)
                if not deps and other not in ordered and other not in ready:
                    ready.append(other)
    ordered.extend(sorted((m for m in wiped if m not in ordered), key=str))
    return ordered


def _rows(
    model: Model, ids: list[str] | None, wiped: set[Model], seen: tuple[Model, ...] = ()
) -> models.QuerySet[models.Model] | None:
    manager = model._base_manager  # check_tenancy: allow — 테넌트를 통째로 지운다
    if _tenant_field(model):
        if ids is not None:
            return manager.filter(tenant_id__in=ids)
        # 전역 행(테넌트 없음 — 전역 역할 등)은 시드의 일부라 남긴다.
        return (
            manager.exclude(tenant__isnull=True)
            if model._meta.get_field("tenant").null
            else manager.all()
        )
    if ids is None:
        return manager.all()
    if model in seen:
        return None
    query = Q()
    for field in _fks(model):
        target = field.related_model
        if target in wiped and isinstance(target, type):
            sub = _rows(target, ids, wiped, (*seen, model))
            if sub is not None:
                query |= Q(**{f"{field.name}__in": sub.values("pk")})
    return manager.filter(query) if query else None


def _discard_files(ids: list[str] | None) -> int:
    count = 0
    files = StoredFile._base_manager.exclude(  # check_tenancy: allow — 모든 테넌트의 파일
        status=StoredFile.Status.DELETED
    )
    if ids is not None:
        files = files.filter(tenant_id__in=ids)
    for stored in files.select_related("tenant"):
        try:
            with with_tenant(stored.tenant):
                service.discard_file(stored)
            count += 1
        except Exception:  # 바이트가 이미 없어도 계속한다 — 행은 아래에서 지운다
            log.warning("저장소 파일 정리 실패", exc_info=True)
    return count


def wipe(tenant_ids: list[str] | None) -> None:
    """`tenant_ids`(None 이면 모두)의 데이터를 지운다. `Tenant` 행은 부르는 쪽이 정리한다."""
    order = _wiped()
    wiped = set(order)
    _discard_files(tenant_ids)
    # MySQL 은 외래 키 검사를 미룰 수 없어 잠시 끈다(Django 가 세션 값을 켜고 끈다). PG·SQLite 는
    # 외래 키가 트랜잭션 끝까지 미뤄져 있고, 그래도 의존 순서(`_wiped`)대로 지운다.
    with connection.constraint_checks_disabled(), transaction.atomic():
        for model in order:
            rows = _rows(model, tenant_ids, wiped)
            if rows is not None:
                rows._raw_delete(rows.db)


def drop_visitors(ids: list[str]) -> int:
    """방문자 테넌트들의 데이터와 테넌트 행을 지운다."""
    if not ids:
        return 0
    wipe(ids)
    Tenant.objects.filter(pk__in=ids)._raw_delete(Tenant.objects.db)
    return len(ids)


def sweep_expired() -> int:
    ids = list(
        VisitorTenant.objects.filter(expires_at__lte=now()).values_list("tenant_id", flat=True)
    )
    return drop_visitors(ids)


def reset_all() -> dict[str, int]:
    """방문자 전부 + 시드 테넌트 데이터를 지우고 시드를 다시 깐다.

    이 서버의 다른 테넌트(방문자·시드가 아닌 것)는 건드리지 않는다 — 지울 테넌트 식별을 꼭 좁힌다.
    """
    visitor_ids = list(VisitorTenant.objects.values_list("tenant_id", flat=True))
    seed_ids = list(Tenant.objects.filter(slug=TENANT_SLUG).values_list("pk", flat=True))
    wipe([*visitor_ids, *seed_ids])
    Tenant.objects.filter(pk__in=visitor_ids)._raw_delete(Tenant.objects.db)
    Session.objects.all().delete()
    Counter.objects.all().delete()
    seed(TENANT_SLUG, TENANT_NAME, conf.limits().password, today=conf.seed_day())
    from public import seedstamp  # 순환을 피해 늦게 부른다(seedstamp 가 reset 을 쓴다)

    seedstamp.record()
    return {"visitors": len(visitor_ids)}
