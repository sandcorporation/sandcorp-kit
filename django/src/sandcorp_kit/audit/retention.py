"""감사 기록의 보관 기간 파기 — `AuditEvent` 를 지우는 유일한 길(spec audit.md 「보관 기간」).

`AUDIT["RETENTION"]` 이 없으면 아무것도 지우지 않는다. 테넌트 문맥 없이 모든 행을 본다(테넌트가
없는 행·지워진 테넌트의 행 포함). 사슬에 든 행은 사슬의 앞쪽부터 지우고 닻을 옮기며, 사슬에 들지
않은 행은 시각으로 지운다. 한 트랜잭션은 `batch` 행까지라 중간에 멈춰도 다음에 이어서 지운다.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import DEFAULT_DB_ALIAS, models, transaction

from sandcorp_kit.audit.chain import row_fault, trim_front
from sandcorp_kit.audit.ip import audit_section
from sandcorp_kit.audit.models import AuditChainHead, AuditEvent
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitConfigError

log = logging.getLogger("sandcorp_kit.audit")

BATCH = 1000
_SPAN = re.compile(r"^(\d+)\s*(d|m|y)$")
_UNIT_DAYS = {"d": 1, "m": 30, "y": 365}
_MAX_DAYS = 1000 * 365  # 더 길면 `지금 - 기간` 이 달력을 벗어난다


def parse_span(raw: str) -> timedelta | None:
    """보관 기간 `"365d"`·`"18m"`(30일씩)·`"2y"`(365일씩). 꼴이 틀리면 None."""
    found = _SPAN.match(raw.strip().lower())
    if found is None:
        return None
    days = int(found[1]) * _UNIT_DAYS[found[2]]
    return timedelta(days=days) if days <= _MAX_DAYS else None


def retention() -> timedelta | None:
    """`AUDIT["RETENTION"]`. 없거나 None 이면 None(지우지 않는다), 틀리면 설정 오류."""
    raw = audit_section().get("RETENTION")
    if raw is None:
        return None
    span = parse_span(raw) if isinstance(raw, str) else None
    if not span:  # 0일은 방금 쓴 기록까지 지운다
        raise KitConfigError(f"AUDIT.RETENTION 은 `365d`·`18m`·`2y` 꼴(1일 이상): {raw!r}")
    return span


@dataclass(frozen=True, slots=True)
class Purged:
    removed: int = 0
    broken: tuple[str, ...] = ()  # 끊긴 곳에서 파기를 멈춘 사슬


def purge_expired(
    at: datetime | None = None, *, using: str = DEFAULT_DB_ALIAS, batch: int = BATCH
) -> Purged:
    """보관 기간이 지난 감사 기록(업무 변경·보안 기록)을 지운다.

    **바깥 트랜잭션 없이** 부른다(안에서 부르면 `RuntimeError`) — `batch` 행마다 커밋한다.
    """
    span = retention()
    if span is None:
        return Purged()
    cutoff = (at or now()) - span
    removed = 0
    broken: list[str] = []
    names = AuditChainHead.objects.using(using).order_by("chain").values_list("chain", flat=True)
    for name in list(names):
        count, intact = _purge_chain(name, cutoff, using, batch)
        removed += count
        if not intact:
            broken.append(name)
            log.error("감사 사슬 %s 가 끊겨 있어 끊긴 곳에서 보관 기간 파기를 멈췄다", name)
    removed += _purge_unchained(cutoff, using, batch)
    return Purged(removed, tuple(broken))


def _purge_chain(name: str, cutoff: datetime, using: str, batch: int) -> tuple[int, bool]:
    """사슬 하나의 앞쪽 — `(지운 수, 끊김 없음)`.

    끊긴 행(빠진 칸·고친 행)은 지우지 않고 멈춘다. 지우면 `kit_audit_verify` 가 찾을 흔적이
    없어진다.
    """
    rows = AuditEvent.objects.using(using).filter(chain=name)
    first = rows.order_by("chain_seq").first()
    if first is None or first.at >= cutoff:
        return 0, True  # 지울 것이 없는 사슬은 잠그지 않는다
    removed = 0
    while True:
        with transaction.atomic(using=using, durable=True):
            heads = AuditChainHead.objects.using(using).select_for_update()
            head = heads.filter(pk=name).first()
            if head is None:
                return removed, True
            seq, prev = head.anchor_seq, head.anchor_hash
            intact = True

            def seq_of(row: AuditEvent) -> int | None:
                nonlocal seq, prev, intact
                if row.at >= cutoff:
                    return None
                if row_fault(row, seq + 1, prev) is not None:
                    intact = False
                    return None
                seq, prev = seq + 1, row.row_hash
                return seq

            count, last = trim_front(rows, after=head.anchor_seq, seq_of=seq_of, limit=batch)
            if last is not None:
                head.anchor_seq, head.anchor_hash = seq, prev
                head.save(using=using, update_fields=["anchor_seq", "anchor_hash"])
        removed += count
        if count < batch:
            return removed, intact


def _purge_unchained(cutoff: datetime, using: str, batch: int) -> int:
    """사슬에 들지 않은 행(`HASH_CHAIN` 이 꺼진 동안 쓴 것)."""
    events = AuditEvent.objects.using(using)
    old = events.filter(at__lt=cutoff)
    removed = 0
    # 테넌트(없음·지워진 것 포함)마다 — `(tenant, at)` 색인을 탄다.
    for tenant_id in list(old.values_list("tenant_id", flat=True).distinct()):
        scope = old.filter(tenant_id=tenant_id, chain="").order_by("at")
        while True:
            with transaction.atomic(using=using, durable=True):
                ids = list(scope.values_list("pk", flat=True)[:batch])
                if ids:  # 막아 둔 `delete` 를 우회한다
                    removed += models.QuerySet.delete(events.filter(pk__in=ids))[0]
            if len(ids) < batch:
                break
    return removed
