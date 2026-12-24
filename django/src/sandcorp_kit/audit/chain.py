"""`HASH_CHAIN` — 행마다 앞 행의 해시를 잇는다(spec/modules/audit.md 「해시 사슬」).

사슬은 `<kind>:<tenant_id>`(테넌트가 없으면 `<kind>:-`)마다 하나다. 사슬에 붙일 때
`AuditChainHead` 행을 잠그므로 같은 사슬의 쓰기는 한 줄로 선다(잠금은 트랜잭션 끝까지).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import IntegrityError, connections, models, transaction

from sandcorp_kit.audit.models import GENESIS, AuditChainHead, AuditEvent
from sandcorp_kit.core.conf import kit_settings

__all__ = [
    "GENESIS",
    "Break",
    "append",
    "canonical",
    "chain_name",
    "enabled",
    "format_at",
    "hash_input",
    "row_fault",
    "row_hash",
    "trim_front",
    "verify",
]
# 해시 입력에 넣는 열(`row_hash` 는 빼고 `prev_hash` 는 넣는다).
HASHED_FIELDS = (
    "id",
    "chain",
    "chain_seq",
    "kind",
    "tenant",
    "at",
    "actor_sub",
    "actor_kind",
    "actor_display",
    "via",
    "action",
    "target_type",
    "target_id",
    "changes",
    "meta",
    "request_id",
    "ip",
    "result",
    "prev_hash",
)


def enabled() -> bool:
    audit = kit_settings().get("AUDIT", {})
    return bool(isinstance(audit, Mapping) and audit.get("HASH_CHAIN", False))


def chain_name(kind: str, tenant_id: str | None) -> str:
    return f"{kind}:{tenant_id or '-'}"


def format_at(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical(row: Mapping[str, object]) -> bytes:
    """해시 입력. 키 코드 포인트 순, 공백 없음, 비 ASCII 그대로, UTF-8."""
    text = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def hash_input(event: AuditEvent) -> dict[str, object]:
    values: dict[str, object] = {}
    for name in HASHED_FIELDS:
        if name == "tenant":
            values[name] = event.tenant_id  # 관계를 읽지 않는다(질의 없음)
        elif name == "at":
            values[name] = format_at(event.at)
        else:
            values[name] = getattr(event, name)
    return values


def row_hash(event: AuditEvent) -> str:
    return hashlib.sha256(canonical(hash_input(event))).hexdigest()


def append(event: AuditEvent, using: str) -> None:
    """사슬 머리를 잠그고 `event` 를 다음 칸으로 저장한다. 바깥 트랜잭션이 있으면 그 안에서."""
    event.chain = chain_name(event.kind, event.tenant_id)
    with transaction.atomic(using=using):
        head = _lock_head(event.chain, using)
        event.chain_seq = head.last_seq + 1
        event.prev_hash = head.last_hash
        event.row_hash = row_hash(event)
        event.save(using=using, force_insert=True)
        head.last_seq = event.chain_seq
        head.last_hash = event.row_hash
        head.save(using=using, update_fields=["last_seq", "last_hash"])


def _lock_head(chain: str, using: str) -> AuditChainHead:
    heads = AuditChainHead.objects.using(using)
    if connections[using].vendor == "mysql":
        # 없는 키를 잠그는 읽기는 MySQL 에서 틈 잠금이 되어 다른 연결(보안 기록)의 머리 만들기를
        # 막는다. 그래서 잠그지 않고 있는지 보고, 없으면 먼저 넣은 뒤 잠근다.
        if heads.filter(pk=chain).exists():
            return heads.select_for_update().get(pk=chain)
    else:
        # 없는 키를 잠그는 읽기가 틈 잠금이 되지 않는 DB(PostgreSQL·SQLite)는 곧바로 잠그고 읽는다 —
        # 머리가 있으면(대개) 질의 하나가 준다. 없으면 아래에서 먼저 넣은 뒤 잠근다.
        found = heads.select_for_update().filter(pk=chain).first()
        if found is not None:
            return found
    try:
        with transaction.atomic(using=using):
            heads.create(chain=chain, last_seq=0, last_hash=GENESIS)
    except IntegrityError:
        pass  # 다른 쓰기가 먼저 만들었다
    return heads.select_for_update().get(pk=chain)


@dataclass(frozen=True, slots=True)
class Break:
    chain: str
    seq: int
    reason: str

    def __str__(self) -> str:
        return f"{self.chain} #{self.seq}: {self.reason}"


def trim_front[M: models.Model](
    rows: models.QuerySet[M],
    *,
    after: int,
    seq_of: Callable[[M], int | None],
    limit: int | None = None,
) -> tuple[int, M | None]:
    """한 사슬의 닻(`after`) 뒤 **앞쪽** 행을 지운다 — `(지운 수, 지운 마지막 행)`.

    `seq_of(row)` 는 지워도 되는 행이면 칸 번호, 남겨야 하는 행이면 None 이다. 처음 남기는 행에서
    멈춘다(사슬은 앞쪽부터만 잘라야 이어진다). 감사·접속기록의 보관 기간 파기만 부른다. 부르는 쪽이
    사슬 머리를 잠근 트랜잭션 안에서 부르고, 같은 트랜잭션에서 닻을 마지막 행으로 옮긴다.
    """
    removed, upto = 0, after
    last: M | None = None
    found = rows.filter(chain_seq__gt=after).order_by("chain_seq")
    for row in (found if limit is None else found[:limit]).iterator():
        seq = seq_of(row)
        if seq is None:
            break
        removed, last, upto = removed + 1, row, seq
    if last is not None:
        # 막아 둔 `delete` 를 우회하는 자리
        models.QuerySet.delete(rows.filter(chain_seq__lte=upto))
    return removed, last


def verify(
    chain: str | None = None, using: str = "default"
) -> Iterator[tuple[str, int, Break | None]]:
    """사슬마다 `(이름, 행 수, 첫 끊김 또는 None)`."""
    heads = AuditChainHead.objects.using(using)
    rows = AuditEvent.objects.using(using).exclude(chain="")
    names = sorted(
        set(heads.values_list("chain", flat=True))
        | set(rows.values_list("chain", flat=True).distinct())
    )
    for name in names:
        if chain is not None and name != chain:
            continue
        while True:
            head = heads.filter(pk=name).first()
            count, broken = _verify_one(name, head, rows.filter(chain=name))
            # 검사하는 사이 보관 기간 파기가 닻을 옮겼으면 끊김이 아니다 — 새 닻부터 다시 본다.
            if broken is None or head is None:
                break
            moved = heads.filter(pk=name).values_list("anchor_seq", flat=True).first()
            if moved == head.anchor_seq:
                break
        yield name, count, broken


def row_fault(event: AuditEvent, seq: int, prev_hash: str) -> str | None:
    """`event` 가 사슬의 `seq` 칸·`prev_hash` 뒤에 맞지 않는 까닭. 맞으면 None."""
    if event.chain_seq != seq:
        return f"칸 번호가 {event.chain_seq} — 앞 행이 빠졌다"
    if event.prev_hash != prev_hash:
        return "prev_hash 가 앞 행의 row_hash 와 다르다"
    if row_hash(event) != event.row_hash:
        return "row_hash 가 내용과 다르다 — 행이 바뀌었다"
    return None


def _verify_one(
    name: str, head: AuditChainHead | None, rows: models.QuerySet[AuditEvent]
) -> tuple[int, Break | None]:
    expected_prev = GENESIS if head is None else head.anchor_hash
    seq = 0 if head is None else head.anchor_seq
    count = 0
    for event in rows.order_by("chain_seq").iterator():
        seq += 1
        count += 1
        if (fault := row_fault(event, seq, expected_prev)) is not None:
            return count, Break(name, seq, fault)
        expected_prev = event.row_hash
    if head is None:
        return count, Break(name, seq, "사슬 머리가 없다")
    if head.last_seq != seq or head.last_hash != expected_prev:
        return count, Break(
            name, head.last_seq, f"머리는 #{head.last_seq} 인데 행은 #{seq} 까지 — 끝 행이 빠졌다"
        )
    return count, None
