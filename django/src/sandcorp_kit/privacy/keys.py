"""키 회전·재암호화·운영 제거·폐기·인덱스 재계산(spec/modules/privacy.md 「암호화」).

흐름: 새 키를 묶음 맨 앞에 두면(쓰기 키) 새로 쓰는 값은 새 키 → `rotate` 가 옛 값을 일괄
재암호화(`RotationRun` 에 진행률) → 옛 키로 된 값이 0 이면 `retire <kid>` → 운영 묶음에서 키를
빼 복구 보관소로 옮긴다 → 그 키로 된 마지막 백업이 사라질 때(`retired_at` + 백업 보관 기간)
`destroy <kid>`. 백업은 재암호화하지 않는다 — 복원할 때 복구 키를 일시 적재했다가 `rotate` 로
현재 키로 바꾼다.

모든 행은 **모든 테넌트** 것을 본다(키는 테넌트가 아니라 배포의 것이다) — 그래서 거르지 않는
매니저(`_base_manager`)를 쓴다.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta

from django.apps import apps
from django.db import models
from django.db.models import F
from django.db.models.functions import Cast

from sandcorp_kit.core import crypto
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.encfields import BlindIndexField, EncryptedField, Unreadable, blind_field
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.privacy import access, retention
from sandcorp_kit.privacy.models import KeyRecord, RotationRun

BATCH = 200
DEFAULT_BACKUP_RETENTION = "6m"


@dataclass(frozen=True, slots=True)
class Column:
    model: type[models.Model]
    field: EncryptedField

    @property
    def label(self) -> str:
        return f"{self.model._meta.label}.{self.field.name}"

    def rows(self) -> models.QuerySet[models.Model]:
        """거르지 않는 질의 + 열의 **봉인된 그대로** 값(`_raw`) 주석."""
        base = self.model._base_manager.all()  # check_tenancy: allow — 키는 모든 테넌트의 것
        raw = Cast(F(self.field.name), output_field=models.TextField())
        annotated: models.QuerySet[models.Model] = base.annotate(_raw=raw)
        return annotated


def columns() -> list[Column]:
    found: list[Column] = []
    for model in apps.get_models():
        for item in model._meta.concrete_fields:
            if isinstance(item, EncryptedField):
                found.append(Column(model, item))
    return found


def backup_retention() -> timedelta:
    raw = str(access.privacy_settings().get("BACKUP_RETENTION", DEFAULT_BACKUP_RETENTION))
    return retention.parse_period(raw)


def _with_prefix(rows: models.QuerySet[models.Model], kid: str) -> models.QuerySet[models.Model]:
    return rows.filter(_raw__startswith=f"{crypto.PREFIX}:{kid}:")


def count_kid(kid: str) -> int:
    return sum(_with_prefix(c.rows(), kid).count() for c in columns())


def _stale(column: Column, current: str) -> models.QuerySet[models.Model]:
    """재암호화가 필요한 행 — 비어 있지 않고 쓰기 키로 봉인되지 않은 것(봉인 전 옛 값 포함)."""
    return (
        column.rows()
        .exclude(_raw__startswith=f"{crypto.PREFIX}:{current}:")
        .exclude(_raw="")
        .exclude(_raw__isnull=True)
    )


@dataclass(slots=True)
class Status:
    current: str
    operating: list[str]
    recovery: list[str]
    retired: list[str]
    destroyed: list[str]
    by_kid: dict[str, int] = field(default_factory=dict)
    plaintext: int = 0
    unindexed: list[str] = field(default_factory=list)


CORRUPT = "(corrupt)"  # `Status.by_kid` 의 칸 — 키 id 를 믿을 수 없는 손상 봉투


def status() -> Status:
    ring = crypto.keys()
    records = list(KeyRecord.objects.all())
    found = Status(
        current=ring.current,
        operating=sorted(ring.operating),
        recovery=sorted(ring.recovery),
        retired=sorted(r.kid for r in records if r.retired_at and not r.destroyed_at),
        destroyed=sorted(r.kid for r in records if r.destroyed_at),
    )
    for column in columns():
        for sealed in column.rows().exclude(_raw="").values_list("_raw", flat=True):
            kid = crypto.key_id_of(str(sealed))
            if kid is None and crypto.is_envelope(sealed):
                found.by_kid[CORRUPT] = found.by_kid.get(CORRUPT, 0) + 1  # 형식이 손상된 봉투
            elif kid is None:
                found.plaintext += 1
            else:
                found.by_kid[kid] = found.by_kid.get(kid, 0) + 1
    found.unindexed = list(unindexed())
    return found


def rotate() -> RotationRun:
    """옛 키(또는 봉인 전)의 값을 쓰기 키로 다시 봉인한다. 다시 돌려도 이어서 한다.

    풀 수 없는 값(키가 묶음에 없다)이 있으면 그 행은 건너뛰고 실패로 끝낸다 — 복구 키를 적재한 뒤
    다시 돌린다."""
    current = crypto.keys().current
    cols = columns()
    run = RotationRun.objects.create(
        target_kid=current, total=sum(_stale(c, current).count() for c in cols)
    )
    failed = 0
    for column in cols:
        failed += _rotate_column(column, current, run)
    run.status = RotationRun.Status.FAILED if failed else RotationRun.Status.DONE
    run.finished_at = now()
    run.save(update_fields=["status", "finished_at"])
    return run


def _companion(column: Column) -> BlindIndexField | None:
    return blind_field(column.model, column.field.name)


def _rotate_column(column: Column, current: str, run: RotationRun) -> int:
    failed = 0
    skip: list[object] = []
    companion = _companion(column)
    aad = column.field.aad()
    while True:
        stale = _stale(column, current).exclude(pk__in=skip)
        batch = list(stale.order_by("pk")[:BATCH].values_list("pk", "_raw"))
        if not batch:
            return failed
        opened = 0
        for pk, raw in batch:
            try:
                plain = crypto.unseal(raw, aad) if crypto.is_envelope(raw) else str(raw)
            except crypto.DecryptionFailed:
                failed += 1
                skip.append(pk)
                continue
            values: dict[str, object] = {column.field.name: plain}
            if companion is not None:
                values[companion.name] = companion.index_for(plain)
            rows = column.model._base_manager.filter(pk=pk)  # check_tenancy: allow — 키 회전
            rows.update(**values)  # check_tenancy: allow — 값은 그대로, 봉인만 다시
            opened += 1
        run.done += opened
        run.save(update_fields=["done"])


def retire(kid: str) -> KeyRecord:
    """옛 키를 운영 묶음에서 뺀다 — 그 키로 봉인된 값이 하나라도 남아 있으면 거부."""
    ring = crypto.keys()
    if kid == ring.current:
        raise Conflict("지금 쓰기 키는 운영에서 뺄 수 없다 — 새 키를 맨 앞에 두고 rotate 한 뒤")
    left = count_kid(kid)
    if left:
        raise Conflict(f"키 {kid} 로 봉인된 값이 {left}건 남아 있다 — rotate 로 다시 봉인한다")
    record, _ = KeyRecord.objects.get_or_create(kid=kid)
    if record.retired_at is None:
        record.retired_at = now()
        record.save(update_fields=["retired_at"])
    return record


def destroy(kid: str) -> KeyRecord:
    """폐기 — 그 키로 된 암호문이 든 마지막 백업이 보관 기간으로 사라진 뒤에만(`retired_at` +
    `PRIVACY.BACKUP_RETENTION`, 기본 6개월)."""
    record = KeyRecord.objects.filter(kid=kid).first()
    if record is None or record.retired_at is None:
        raise Conflict(f"키 {kid} 는 아직 운영에서 빼지 않았다 — retire 가 먼저")
    allowed = record.retired_at + backup_retention()
    if now() < allowed:
        raise Conflict(f"키 {kid} 는 {allowed:%Y-%m-%d} 이후에 폐기할 수 있다(백업 보관 기간)")
    if record.destroyed_at is None:
        record.destroyed_at = now()
        record.save(update_fields=["destroyed_at"])
    return record


def reindex() -> int:
    """블라인드 인덱스를 지금의 인덱스 키로 다시 계산한다. 바뀐 행 수."""
    changed = 0
    for model in apps.get_models():
        for item in model._meta.concrete_fields:
            if isinstance(item, BlindIndexField):
                changed += _reindex_field(model, item)
    return changed


def _reindex_field(model: type[models.Model], item: BlindIndexField) -> int:
    changed = 0
    last: object = None
    while True:
        rows = model._base_manager.order_by("pk")  # check_tenancy: allow — 모든 테넌트
        if last is not None:
            rows = rows.filter(pk__gt=last)
        batch = list(rows[:BATCH].values_list("pk", item.source, item.name))
        if not batch:
            return changed
        for pk, plain, current in batch:
            if isinstance(plain, Unreadable):
                continue  # 원본을 모른다 — 저장된 인덱스를 둔다(복구 키를 적재한 뒤 다시)
            want = item.index_for(plain)
            if want != current:
                target = model._base_manager.filter(pk=pk)  # check_tenancy: allow — 모든 테넌트
                target.update(**{item.name: want})  # check_tenancy: allow — 인덱스 다시 계산
                changed += 1
        last = batch[-1][0]


def unindexed() -> Iterator[str]:
    """블라인드 인덱스가 비어 있는데 원본은 있는 열 — `status` 가 보인다."""
    for column in columns():
        companion = blind_field(column.model, column.field.name)
        if companion is None:
            continue
        missing = column.rows().filter(**{companion.name: ""}).exclude(_raw="")
        if missing.exists():
            yield f"{column.model._meta.label}.{companion.name}"


def key_problems() -> list[str]:
    """운영·복구 묶음이 기록과 어긋난 것 — 운영 묶음에 남은 retired·destroyed 키, 복구 묶음에 남은
    destroyed 키. DB 한 질의."""
    records = list(KeyRecord.objects.all())
    if not records:
        return []  # 키를 한 번도 운영에서 빼지 않았다 — 키 설정이 없어도 준비된 것
    ring = crypto.keys()
    problems: list[str] = []
    for record in records:
        if record.kid in ring.operating:
            problems.append(f"retired_key_in_use:{record.kid}")
        elif record.destroyed_at and record.kid in ring.recovery:
            problems.append(f"destroyed_key_present:{record.kid}")
    return problems


def readiness() -> str:
    """`/readyz` 의 `privacy` 항목 — 파기 재적용이 밀렸거나 빼야 할 키가 운영 묶음에 있으면 까닭."""
    state = retention.replay_state()
    if state != "ok":
        return f"purge_replay_{state}"
    problems = key_problems()
    return problems[0] if problems else "ok"


__all__ = [
    "columns",
    "count_kid",
    "destroy",
    "key_problems",
    "readiness",
    "reindex",
    "retire",
    "rotate",
    "status",
    "unindexed",
]
