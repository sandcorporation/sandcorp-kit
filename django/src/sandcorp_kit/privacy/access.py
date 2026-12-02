"""접속기록 쓰기·검증·보관 파기(spec/modules/privacy.md 「접속기록」).

- `record(...)` 는 문맥 테넌트의 사슬 머리를 잠그고 다음 칸에 행을 붙인다(감사 `HASH_CHAIN` 설정과
  무관하게 항상 사슬). 바깥 트랜잭션이 있으면 그 안에서 — 읽기 요청도 접속기록 한 줄을 남긴다.
- `verify(tenant)` 는 닻(보관 파기가 옮긴 자리)부터 끝까지 사슬을 검사한다.
- `purge_expired()` 는 보관 기간(`PRIVACY.ACCESS_LOG_RETENTION`, 기본 1년)이 지난 **앞쪽** 행만
  지우고 닻을 옮긴다. 이 함수 밖에는 지우는 길이 없다(`AccessLog` 의 질의 집합은 막혀 있다).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import IntegrityError, models, transaction

from sandcorp_kit.audit.chain import GENESIS, canonical, format_at
from sandcorp_kit.audit.context import current_actor, current_audit_context
from sandcorp_kit.audit.record import NUL_MARK, jsonable, without_nul
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.privacy.models import AccessChainHead, AccessLog

# 해시 입력 열(`row_hash` 는 뺀다).
HASHED_FIELDS = (
    "id",
    "tenant",
    "at",
    "user_id",
    "actor_kind",
    "actor_display",
    "ip",
    "action",
    "target_type",
    "target_id",
    "count",
    "reason",
    "detail",
    "request_id",
    "chain_seq",
    "prev_hash",
)
REASON_MAX = 500
DEFAULT_RETENTION = "1y"
# 개인정보처리시스템 접속기록 보관 하한(안전성 확보조치 기준 제8조①) — 이보다 짧게 못 둔다.
MIN_RETENTION = timedelta(days=365)
_RETENTION = re.compile(r"^(\d+)\s*(d|m|y)$")
_UNIT_DAYS = {"d": 1, "m": 30, "y": 365}


def privacy_settings() -> Mapping[str, object]:
    value = kit_settings().get("PRIVACY", {})
    return value if isinstance(value, Mapping) else {}


def retention() -> timedelta:
    """`ACCESS_LOG_RETENTION` — `"365d"`·`"18m"`·`"2y"`. 틀리거나 1년보다 짧으면 설정 오류."""
    raw = str(privacy_settings().get("ACCESS_LOG_RETENTION", DEFAULT_RETENTION))
    found = _RETENTION.match(raw.strip().lower())
    if found is None:
        raise KitConfigError(f"PRIVACY.ACCESS_LOG_RETENTION 은 `365d`·`18m`·`2y` 꼴: {raw!r}")
    span = timedelta(days=int(found[1]) * _UNIT_DAYS[found[2]])
    if span < MIN_RETENTION:
        raise KitConfigError("PRIVACY.ACCESS_LOG_RETENTION 은 1년보다 짧을 수 없다")
    return span


def reason_required() -> bool:
    """내보내기·다운로드의 사유 입력을 강제하나(`PRIVACY.REQUIRE_REASON`, 기본 켬)."""
    return bool(privacy_settings().get("REQUIRE_REASON", True))


def reason_required_for_reveal() -> bool:
    """단건 원문 열람에도 사유를 강제하나(`PRIVACY.REQUIRE_REVEAL_REASON`, 기본 끔).

    주민번호는 이 설정과 무관하게 늘 사유가 필요하다."""
    return bool(privacy_settings().get("REQUIRE_REVEAL_REASON", False))


def chain_name(tenant_id: str) -> str:
    return f"access:{tenant_id}"


def hash_input(row: AccessLog) -> dict[str, object]:
    values: dict[str, object] = {}
    for name in HASHED_FIELDS:
        if name == "tenant":
            values[name] = row.tenant_id
        elif name == "at":
            values[name] = format_at(row.at)
        else:
            values[name] = getattr(row, name)
    return values


def row_hash(row: AccessLog) -> str:
    return hashlib.sha256(canonical(hash_input(row))).hexdigest()


def _plain(value: str) -> str:
    """PostgreSQL `text` 가 저장하지 못하는 NUL 을 눈에 보이는 표지로(감사 `save` 와 같은 치환)."""
    return value.replace("\x00", NUL_MARK)


def record(
    action: str,
    *,
    target_type: str = "",
    target_id: object = "",
    count: int = 1,
    reason: str = "",
    detail: Mapping[str, object] | None = None,
    principal: Principal | None = None,
) -> AccessLog:
    """접속기록 한 줄. 행위자는 `principal`(없으면 감사 문맥), 접속지·요청 번호는 감사 문맥."""
    tenant = current_tenant()
    actor = current_actor()
    ctx = current_audit_context()
    # 사용자가 보낸 값(사유·대상·세부)에 든 NUL 은 해시 전에 바꾼다 — 저장하는 값과 해시가 같다.
    cleaned = without_nul(jsonable(dict(detail or {})))
    row = AccessLog(
        tenant=tenant,
        at=now(),
        user_id=_plain(principal.sub if principal is not None else actor.sub),
        actor_kind=_plain(principal.kind if principal is not None else actor.kind),
        actor_display=_plain(principal.display if principal is not None else actor.display),
        ip="" if ctx is None else _plain(ctx.ip),
        action=_plain(action),
        target_type=_plain(target_type),
        target_id="" if target_id in (None, "") else _plain(str(target_id)),
        count=count,
        reason=_plain(reason).strip()[:REASON_MAX],
        detail=cleaned if isinstance(cleaned, dict) else {},
        request_id="" if ctx is None else _plain(ctx.request_id),
    )
    with transaction.atomic():
        head = _lock_head(chain_name(tenant.pk))
        row.chain_seq = head.last_seq + 1
        row.prev_hash = head.last_hash
        row.row_hash = row_hash(row)
        row.save()
        head.last_seq = row.chain_seq
        head.last_hash = row.row_hash
        head.save(update_fields=["last_seq", "last_hash"])
    return row


def _lock_head(chain: str) -> AccessChainHead:
    # 없는 키를 잠그는 읽기는 MySQL 에서 틈 잠금이 된다 — 있는지 먼저 보고, 없으면 넣은 뒤 잠근다.
    if not AccessChainHead.objects.filter(pk=chain).exists():
        try:
            with transaction.atomic():
                AccessChainHead.objects.create(chain=chain, last_seq=0, last_hash=GENESIS)
        except IntegrityError:
            pass  # 다른 쓰기가 먼저 만들었다
    head = AccessChainHead.objects.select_for_update()
    return head.get(pk=chain)  # check_tenancy: allow — 키가 `access:<테넌트>`(테넌트 열 없는 표)


@dataclass(frozen=True, slots=True)
class Break:
    chain: str
    seq: int
    reason: str

    def __str__(self) -> str:
        return f"{self.chain} #{self.seq}: {self.reason}"


def verify() -> tuple[int, Break | None]:
    """문맥 테넌트의 사슬 — `(검사한 행 수, 첫 끊김 또는 None)`."""
    name = chain_name(current_tenant().pk)
    head = AccessChainHead.objects.filter(pk=name).first()
    anchor_seq = 0 if head is None else head.anchor_seq
    expected_prev = GENESIS if head is None else head.anchor_hash
    seq = anchor_seq
    count = 0
    for row in AccessLog.objects.order_by("chain_seq").iterator():
        seq += 1
        count += 1
        if row.chain_seq != seq:
            return count, Break(name, seq, f"칸 번호가 {row.chain_seq} — 앞 행이 빠졌다")
        if row.prev_hash != expected_prev:
            return count, Break(name, seq, "prev_hash 가 앞 행의 row_hash 와 다르다")
        if row_hash(row) != row.row_hash:
            return count, Break(name, seq, "row_hash 가 내용과 다르다 — 행이 바뀌었다")
        expected_prev = row.row_hash
    if head is None:
        return count, None if count == 0 else Break(name, seq, "사슬 머리가 없다")
    if head.last_seq != seq or head.last_hash != expected_prev:
        return count, Break(
            name, head.last_seq, f"머리는 #{head.last_seq} 인데 행은 #{seq} 까지 — 끝 행이 빠졌다"
        )
    return count, None


def purge_expired(at: datetime | None = None) -> int:
    """문맥 테넌트에서 보관 기간이 지난 **앞쪽** 행을 지우고 닻을 옮긴다. 지운 행 수.

    중간에 기간 안의 행이 끼어 있으면 거기서 멈춘다(사슬은 앞쪽부터만 잘라야 이어진다).
    """
    cutoff = (at or now()) - retention()
    name = chain_name(current_tenant().pk)
    removed = 0
    with transaction.atomic():
        if not AccessChainHead.objects.filter(pk=name).exists():
            return 0
        head = _lock_head(name)
        expired = AccessLog.objects.filter(chain_seq__gt=head.anchor_seq).order_by("chain_seq")
        last: AccessLog | None = None
        for row in expired.iterator():
            if row.at >= cutoff:
                break
            last = row
            removed += 1
        if last is None:
            return 0
        doomed = AccessLog.objects.filter(chain_seq__lte=last.chain_seq)
        models.QuerySet.delete(doomed)  # 막아 둔 `delete` 를 우회하는 유일한 자리
        head.anchor_seq = last.chain_seq
        head.anchor_hash = last.row_hash
        head.save(update_fields=["anchor_seq", "anchor_hash"])
    return removed
