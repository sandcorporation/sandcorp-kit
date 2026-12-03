"""`HASH_CHAIN` — 행마다 앞 행의 해시를 잇는다(spec/modules/audit.md 「해시 사슬」).

사슬은 `<kind>:<tenant_id>`(테넌트가 없으면 `<kind>:-`)마다 하나다. 사슬에 붙일 때
`AuditChainHead` 행을 잠그므로 같은 사슬의 쓰기는 한 줄로 선다(잠금은 트랜잭션 끝까지).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import IntegrityError, connections, transaction
from django.db.models import QuerySet

from sandcorp_kit.audit.models import AuditChainHead, AuditEvent
from sandcorp_kit.core.conf import kit_settings

GENESIS = "0" * 64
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


def verify(
    chain: str | None = None, using: str = "default"
) -> Iterator[tuple[str, int, Break | None]]:
    """사슬마다 `(이름, 행 수, 첫 끊김 또는 None)`."""
    heads = {h.chain: h for h in AuditChainHead.objects.using(using).all()}
    rows = AuditEvent.objects.using(using).exclude(chain="")
    names = sorted(set(heads) | set(rows.values_list("chain", flat=True).distinct()))
    for name in names:
        if chain is not None and name != chain:
            continue
        count, broken = _verify_one(name, heads.get(name), rows.filter(chain=name))
        yield name, count, broken


def _verify_one(
    name: str, head: AuditChainHead | None, rows: QuerySet[AuditEvent]
) -> tuple[int, Break | None]:
    expected_prev = GENESIS
    seq = 0
    for event in rows.order_by("chain_seq").iterator():
        seq += 1
        if event.chain_seq != seq:
            return seq, Break(name, seq, f"칸 번호가 {event.chain_seq} — 앞 행이 빠졌다")
        if event.prev_hash != expected_prev:
            return seq, Break(name, seq, "prev_hash 가 앞 행의 row_hash 와 다르다")
        if row_hash(event) != event.row_hash:
            return seq, Break(name, seq, "row_hash 가 내용과 다르다 — 행이 바뀌었다")
        expected_prev = event.row_hash
    if head is None:
        return seq, Break(name, seq, "사슬 머리가 없다")
    if head.last_seq != seq or head.last_hash != expected_prev:
        return seq, Break(
            name, head.last_seq, f"머리는 #{head.last_seq} 인데 행은 #{seq} 까지 — 끝 행이 빠졌다"
        )
    return seq, None
