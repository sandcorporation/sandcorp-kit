"""보관 정책·파기·복원 뒤 재적용(spec/modules/privacy.md 「보관 정책」·「파기 원장」).

```python
register(RetentionPolicy(
    name="student.ended_3y", model=Student, basis_field="ended_on", period="3y",
    action="anonymize", anonymize={"name": "파기됨", "phone": lambda s: f"purged-{s.pk}"},
    legal_hold=[LegalHold(Payment, select=payments_of, basis="전자상거래법 제6조", period="5y")],
    subject_links=lambda s: [DeleteRows(s.attachments.all()), DeleteFiles(files_of(s))],
))
```

파기 한 번(`purge_batch`)은 이 차례를 지킨다 — ① 줄을 **원장에 먼저** 쓴다(실패하면 아무 것도
지우지 않는다) ② 한 트랜잭션에서 법정 보관 분리·딸린 행·정보주체 행·`PurgedSubject`·`PurgeLog`·
워터마크·사건·감사 ③ 커밋 뒤 저장소 파일을 지운다(원장에 있어 다시 돌려도 같다).
`reapply_purges` 는 백업 복원 뒤 원장의 줄을 다시 적용한다 — 이미 없는 행은 건너뛴다.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from django.apps import apps
from django.db import models, transaction
from django.db.models import Q

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import build, current_tenant_id, save
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.encfields import BlindIndexField
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantScoped
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import scoped_update
from sandcorp_kit.privacy import access, ledger, slots
from sandcorp_kit.privacy.models import (
    HeldRecord,
    PendingFile,
    PurgedSubject,
    PurgeLog,
    PurgeWatermark,
)

logger = logging.getLogger(__name__)

PURGED = declare_event("privacy.data.purged")
AUDIT_ACTION = "privacy.purged"
WATERMARK = "ledger"
ACTIONS = ("delete", "anonymize", "archive")
BATCH = 200
_PERIOD = re.compile(r"^(\d+)\s*(d|m|y)$")
_UNIT_DAYS = {"d": 1, "m": 30, "y": 365}


def parse_period(raw: str) -> timedelta:
    found = _PERIOD.match(raw.strip().lower())
    if found is None:
        raise KitConfigError(f"기간은 `30d`·`6m`·`3y` 꼴: {raw!r}")
    return timedelta(days=int(found[1]) * _UNIT_DAYS[found[2]])


# ── 선언 ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DeleteRows:
    """딸린 행을 지운다."""

    rows: models.QuerySet[models.Model]


@dataclass(frozen=True, slots=True)
class ScrubRows:
    """딸린 행의 열을 묘비 값으로 바꾼다(`values` 열 → 상수). 행은 남는다(예: 알림 본문·AI 출력)."""

    rows: models.QuerySet[models.Model]
    values: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class DeleteFiles:
    """저장소 파일(`StoredFile`)을 지운다 — 원본·바이트까지."""

    files: models.QuerySet[models.Model]


Linked = DeleteRows | ScrubRows | DeleteFiles


@dataclass(frozen=True, slots=True)
class LegalHold:
    """법정 보관 대상 — 정보주체가 파기되어도 지우지 않고 `period` 가 끝난 뒤에 파기한다.

    `select(정보주체)` 가 그 정보주체에 딸린 보관 대상 행을, `since_field` 가 기간을 세는 시작 시각
    (행의 날짜·시각 열)을 정한다. 보관 중 읽기는 `read_held`(`privacy.reveal`)로만."""

    model: type[models.Model]
    select: Callable[[models.Model], models.QuerySet[models.Model]]
    basis: str
    period: str = "5y"
    since_field: str = "created_at"


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    name: str
    model: type[models.Model]
    basis_field: str
    period: str
    action: str = "delete"
    filter: Q | None = None
    # anonymize: 열 → 묘비 값(또는 `행 → 값`). 개인정보를 묘비에 섞지 않는다(원장에 그대로 적힌다).
    anonymize: Mapping[str, object] = field(default_factory=dict)
    archive: Callable[[models.Model], None] | None = None
    legal_hold: tuple[LegalHold, ...] = ()
    subject_links: Callable[[models.Model], Iterable[Linked]] | None = None

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise KitConfigError(f"{self.name}: action 은 {', '.join(ACTIONS)}")
        if self.action == "anonymize" and not self.anonymize:
            raise KitConfigError(f"{self.name}: anonymize 에는 열 → 묘비 값이 있어야 한다")
        if self.action == "archive" and self.archive is None:
            raise KitConfigError(f"{self.name}: archive 에는 보내는 함수(archive=)가 있어야 한다")
        parse_period(self.period)
        for hold in self.legal_hold:
            parse_period(hold.period)
        names = {f.name for f in self.model._meta.concrete_fields}
        for column in (self.basis_field, *self.anonymize):
            if column not in names:
                raise KitConfigError(
                    f"{self.name}: {self.model._meta.label} 에 열 {column} 이 없다"
                )

    @property
    def label(self) -> str:
        return self.model._meta.label


_policies: dict[str, RetentionPolicy] = {}


def register(policy: RetentionPolicy) -> None:
    """정책을 등록한다. 주기 작업(`kit_jobs`)이 없으면 오류 — 파기를 돌릴 곳이 없다.
    같은 이름을 다시 등록하면 덮어쓴다(앱 `ready()` 가 시험 안에서 다시 돌아도 멱등)."""
    if not apps.is_installed("sandcorp_kit.jobs"):
        raise KitConfigError(f"보관 정책 {policy.name}: 주기 작업(kit_jobs)이 설치돼 있어야 한다")
    _policies[policy.name] = policy


def policies() -> dict[str, RetentionPolicy]:
    return dict(_policies)


# ── 파기 ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Purged:
    count: int = 0
    held: int = 0


def _values(policy: RetentionPolicy, obj: models.Model) -> dict[str, object]:
    return {k: (v(obj) if callable(v) else v) for k, v in policy.anonymize.items()}


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    return str(value)


def _json_safe(values: Mapping[str, object]) -> dict[str, object]:
    """원장에 적을 수 있는 값(JSON 으로 그대로 직렬화되는 값)으로 — 그 밖은 글자로."""
    return {k: _json_value(v) for k, v in values.items()}


def _plan(policy: RetentionPolicy, obj: models.Model, tenant_id: str, at: datetime) -> ledger.Entry:
    """정보주체 하나의 파기 계획 — 원장 줄. 딸린 행·파일은 지금 읽어 둔다(지운 뒤엔 못 찾는다)."""
    links: list[ledger.Link] = []
    files: list[str] = []
    for linked in policy.subject_links(obj) if policy.subject_links else ():
        if isinstance(linked, DeleteRows):
            label = linked.rows.model._meta.label
            links += [
                ledger.Link(label, str(pk), "delete")
                for pk in linked.rows.values_list("pk", flat=True)
            ]
        elif isinstance(linked, ScrubRows):
            label = linked.rows.model._meta.label
            values = _json_safe(linked.values)
            links += [
                ledger.Link(label, str(pk), "scrub", values)
                for pk in linked.rows.values_list("pk", flat=True)
            ]
        else:
            for stored in linked.files:
                files.append(str(stored.key))  # type: ignore[attr-defined]
    return ledger.Entry(
        id=new_ulid(),
        tenant=tenant_id,
        model=policy.label,
        pk=str(obj.pk),
        policy=policy.name,
        action=policy.action,
        purged_at=at.isoformat(),
        files=tuple(dict.fromkeys(files)),
        links=tuple(links),
        values=_json_safe(_values(policy, obj)) if policy.action == "anonymize" else {},
        holds=_plan_holds(policy, obj),
    )


def _plan_holds(policy: RetentionPolicy, obj: models.Model) -> tuple[ledger.Hold, ...]:
    """법정 보관 표지 — 지우기 전에 읽어 원장에 적는다(복원 뒤 같은 표지를 되살린다)."""
    holds: list[ledger.Hold] = []
    for spec in policy.legal_hold:
        span = parse_period(spec.period)
        for row in spec.select(obj):
            until = getattr(row, spec.since_field) + span
            holds.append(
                ledger.Hold(spec.model._meta.label, str(row.pk), spec.basis, until.isoformat())
            )
    return tuple(holds)


def _scrub(model: type[models.Model], pk: str, values: Mapping[str, object]) -> bool:
    """행의 열을 묘비로 — 블라인드 인덱스 짝도 같이 비운다. 바뀐 것이 있으면 True.
    `update` 라 감사에 남지 않는다."""
    columns = dict(values)
    for found in model._meta.concrete_fields:
        if isinstance(found, BlindIndexField) and found.source in columns:
            columns[found.name] = found.index_for(columns[found.source])
    if not issubclass(model, TenantScoped):
        raise KitConfigError(f"{model._meta.label}: 딸린 행은 TenantScoped 여야 한다")
    row = model._default_manager.filter(pk=pk).first()
    if row is None or all(getattr(row, k) == v for k, v in columns.items()):
        return False
    scoped_update(
        model._default_manager.filter(pk=pk), **columns
    )  # transitions: not-target KeyRecord — 정책이 고른 개인정보 열, 상태 열이 아니다
    return True


def _apply_links(entry: ledger.Entry) -> bool:
    """딸린 행. 문맥 테넌트로 거른 질의라 다른 테넌트의 같은 기본 키는 건드리지 않는다.
    바뀐 것이 있으면 True."""
    changed = False
    for link in entry.links:
        model = apps.get_model(link.model)
        if link.action == "delete":
            changed |= bool(model._default_manager.filter(pk=link.pk).delete()[0])
        else:
            changed |= _scrub(model, link.pk, link.values)
    return changed


def _apply_subject(policy: RetentionPolicy, entry: ledger.Entry) -> bool:
    """정보주체 행을 적용(줄의 `action` 대로). 바뀐 것이 없으면(이미 파기) False."""
    found = policy.model._default_manager.filter(pk=entry.pk).first()
    if found is None:
        return False
    if entry.action == "anonymize":
        columns = dict(entry.values)
        for companion in policy.model._meta.concrete_fields:
            if isinstance(companion, BlindIndexField) and companion.source in columns:
                columns[companion.name] = companion.index_for(columns[companion.source])
        if all(getattr(found, name) == value for name, value in columns.items()):
            return False
        for name, value in columns.items():
            setattr(
                found, name, value
            )  # transitions: not-target KeyRecord — 정책이 고른 개인정보 열, 상태 열이 아니다
        found.save(
            update_fields=list(columns)
        )  # transitions: not-target KeyRecord — 정책이 고른 개인정보 열, 상태 열이 아니다
    else:
        if entry.action == "archive" and policy.archive is not None:
            policy.archive(found)
        found.delete()
    return True


def _hold(entry: ledger.Entry, *, only_existing: bool = False) -> int:
    """원장 줄의 법정 보관 표지를 `HeldRecord` 로. 새로 만든 수. `only_existing`(복원 뒤 재적용)이면
    보관 대상 행이 DB 에 있을 때만 — 이미 만료 파기된 행의 표지를 되살리지 않는다."""
    held = 0
    for hold in entry.holds:
        if (
            only_existing
            and not apps.get_model(hold.model)._default_manager.filter(pk=hold.pk).exists()
        ):
            continue
        _, made = HeldRecord.objects.get_or_create(
            model_label=hold.model,
            object_id=hold.pk,
            defaults={
                "policy": entry.policy,
                "basis": hold.basis,
                "hold_until": datetime.fromisoformat(hold.until),
            },
        )
        held += made
    return held


def _record(entries: list[ledger.Entry], policy: RetentionPolicy, count: int, replay: bool) -> None:
    PurgeLog.objects.create(
        policy=policy.name,
        model_label=policy.label,
        action=policy.action,
        count=count,
        replay=replay,
    )
    bump_watermark(max(e.id for e in entries))
    build_and_save_audit(policy, count)


def build_and_save_audit(policy: RetentionPolicy, count: int) -> None:
    event = build(
        kind=AuditEvent.Kind.CHANGE,
        action=AUDIT_ACTION,
        result=AuditEvent.Result.OK,
        target_type=policy.label,
        target_id="",
        meta={"policy": policy.name, "count": count},
        tenant_id=current_tenant_id(),
    )
    save(event, "default")


def bump_watermark(entry_id: str) -> None:
    mark, _ = PurgeWatermark.objects.get_or_create(name=WATERMARK)
    if entry_id > mark.entry_id:
        mark.entry_id = entry_id
        mark.at = now()
        mark.save(update_fields=["entry_id", "at"])


def _drop_files(keys: Iterable[str]) -> None:
    """저장소 파일 — `StoredFile` 상태를 deleted 로, 바이트 삭제. 이미 없으면 건너뛴다.

    지운 키는 `PendingFile` 에서 뺀다. 하나가 실패해도 나머지는 지우고, 끝에 첫 오류를 올린다 —
    못 지운 키는 `PendingFile` 에 남아 `replay_state` 가 `files_pending` 이 된다."""
    from sandcorp_kit.storage import service
    from sandcorp_kit.storage import slots as storage_slots
    from sandcorp_kit.storage.models import StoredFile

    first: Exception | None = None
    for key in dict.fromkeys(keys):
        try:
            stored = (
                StoredFile.objects.filter(key=key).exclude(status=StoredFile.Status.DELETED).first()
            )
            if stored is not None:
                service.discard_file(stored)  # 기록한 계정에서 지운다(지금 바인딩이 아니다)
            else:
                storage_slots.backend.resolve().delete(key)  # 행이 없는 객체 — 지금 저장소에서
        except Exception as error:
            first = first or error
            continue
        PendingFile.objects.filter(key=key).delete()
    if first is not None:
        raise first


def retry_pending_files() -> int:
    """문맥 테넌트의 못 지운 파일을 다시 지운다. 남은 수는 `PendingFile` 이 말한다."""
    keys = list(
        PendingFile.objects.filter(tenant_id=current_tenant().pk).values_list("key", flat=True)
    )
    _drop_files(keys)
    return len(keys)


def purge_batch(policy: RetentionPolicy, subjects: list[models.Model], at: datetime) -> Purged:
    """정보주체 묶음을 파기한다(모듈 설명의 차례). 원장 쓰기가 실패하면 아무 것도 안 지운다."""
    if not subjects:
        return Purged()
    tenant_id = current_tenant().pk
    entries = [_plan(policy, obj, tenant_id, at) for obj in subjects]
    slots.ledger.resolve().append(entries)
    held = 0
    with transaction.atomic():
        for entry in entries:
            held += _hold(entry)
            _apply_links(entry)
            _apply_subject(policy, entry)
            PurgedSubject.objects.get_or_create(
                model_label=policy.label,
                object_id=entry.pk,
                defaults={"policy": policy.name, "action": policy.action},
            )
        _record(entries, policy, len(entries), replay=False)
        _pend(entries, tenant_id)
        emit(
            PURGED,
            payload={"policy": policy.name, "model": policy.label, "count": len(entries)},
        )
    _drop_files(k for e in entries for k in e.files)
    return Purged(len(entries), held)


def _pend(entries: Iterable[ledger.Entry], tenant_id: str) -> None:
    """지울 파일을 같은 트랜잭션에 적어 둔다 — 커밋 뒤 삭제가 실패해도 못 지운 것이 남는다."""
    for key in dict.fromkeys(k for e in entries for k in e.files):
        PendingFile.objects.get_or_create(key=key, defaults={"tenant_id": tenant_id})


def due(policy: RetentionPolicy, at: datetime) -> Q:
    return Q(**{f"{policy.basis_field}__lte": at - parse_period(policy.period)}) & (
        policy.filter or Q()
    )


def run_policy(
    policy: RetentionPolicy, at: datetime | None = None, *, dry_run: bool = False
) -> int:
    """문맥 테넌트의 기한 지난 정보주체를 파기한다(이미 파기한 행은 건너뛴다). 건수를 돌려준다.

    지난 실행에서 못 지운 파일이 있으면 먼저 다시 지운다(`dry_run` 은 안 한다). 다시 지우기가 또
    실패해도 새 파기는 멈추지 않는다 — 못 지운 파일은 `replay_state`(`files_pending`)가 알린다."""
    at = at or now()
    if not dry_run:
        try:
            retry_pending_files()
        except Exception as error:
            logger.warning(
                "파기한 정보주체의 파일을 다시 지우지 못했다 — files_pending: %s",
                type(error).__name__,  # 종류 이름만 — 원문·traceback 에 개인정보·접근 비밀이 든다
            )
    done = {
        pk
        for pk in PurgedSubject.objects.filter(model_label=policy.label).values_list(
            "object_id", flat=True
        )
    }
    candidates = [
        obj
        for obj in policy.model._default_manager.filter(due(policy, at)).order_by("pk")
        if str(obj.pk) not in done
    ]
    if dry_run:
        return len(candidates)
    total = 0
    for start in range(0, len(candidates), BATCH):
        total += purge_batch(policy, candidates[start : start + BATCH], at).count
    return total


def release_holds(at: datetime | None = None) -> int:
    """법정 보관 기간이 끝난 행을 파기한다(문맥 테넌트). 파기한 건수."""
    at = at or now()
    expired = list(HeldRecord.objects.filter(hold_until__lte=at).order_by("pk"))
    if not expired:
        return 0
    tenant_id = current_tenant().pk
    entries = [
        ledger.Entry(
            id=new_ulid(),
            tenant=tenant_id,
            model=held.model_label,
            pk=held.object_id,
            policy=held.policy,
            action="delete",
            purged_at=at.isoformat(),
        )
        for held in expired
    ]
    slots.ledger.resolve().append(entries)
    with transaction.atomic():
        for held in expired:
            apps.get_model(held.model_label).objects.filter(pk=held.object_id).delete()
        HeldRecord.objects.filter(pk__in=[h.pk for h in expired]).delete()
        PurgeLog.objects.create(
            policy="legal_hold.expired", model_label="*", action="delete", count=len(expired)
        )
        bump_watermark(max(e.id for e in entries))
        emit(PURGED, payload={"policy": "legal_hold.expired", "model": "*", "count": len(expired)})
    return len(expired)


def check_held(principal: Principal, instance: models.Model) -> None:
    """법정 보관 중인 행을 일반 조회 입구가 읽을 때 부른다 — `privacy.reveal` 이 있어야 하고(없으면
    403) 읽으면 접속기록 한 줄. 보관 중이 아닌 행은 아무 일도 안 한다."""
    if not HeldRecord.objects.filter(
        model_label=instance._meta.label, object_id=str(instance.pk)
    ).exists():
        return
    from sandcorp_kit.perm.check import require
    from sandcorp_kit.privacy.models import AccessLog
    from sandcorp_kit.privacy.reveal import SCOPE_REVEAL

    require(principal, SCOPE_REVEAL)
    access.record(
        AccessLog.Action.VIEW,
        target_type=instance._meta.label,
        target_id=instance.pk,
        detail={"held": True},
        principal=principal,
    )


def read_held(principal: Principal, model: type[models.Model]) -> models.QuerySet[models.Model]:
    """법정 보관 중인 행 — `privacy.reveal` 스코프가 있어야 읽는다(접속기록 한 줄)."""
    from sandcorp_kit.perm.check import require
    from sandcorp_kit.privacy.models import AccessLog
    from sandcorp_kit.privacy.reveal import SCOPE_REVEAL

    require(principal, SCOPE_REVEAL)
    ids = HeldRecord.objects.filter(model_label=model._meta.label).values_list(
        "object_id", flat=True
    )
    rows = model._default_manager.filter(pk__in=list(ids))
    access.record(
        AccessLog.Action.VIEW,
        target_type=model._meta.label,
        count=rows.count(),
        detail={"held": True},
        principal=principal,
    )
    return rows


# ── 복원 뒤 재적용 ────────────────────────────────────────────────────────────────


def _policy_for(entry: ledger.Entry) -> RetentionPolicy | None:
    """줄을 쓴 정보주체 정책 — 줄의 모델이 정책의 모델일 때만. 만료 파기 줄(`release_holds`)은
    정책 이름이 학생 정책 그대로여도 모델이 보관 행(결제)이라 정책 없는 줄과 같이 모델로 지운다."""
    policy = _policies.get(entry.policy)
    return policy if policy is not None and policy.label == entry.model else None


def reapply_entry(entry: ledger.Entry) -> bool:
    """원장 줄 하나를 다시 적용한다. 지울 것이 남아 있었으면 True. 모르는 테넌트는 건너뛴다."""
    tenant = Tenant.objects.filter(pk=entry.tenant).first()
    if tenant is None:
        return False
    with with_tenant(tenant), transaction.atomic():
        policy = _policy_for(entry)
        if entry.action == "anonymize" and policy is None:
            raise KitConfigError(
                f"원장의 정책 {entry.policy} 이 등록돼 있지 않다 — 코드·설정을 확인"
            )
        changed = _apply_links(entry)
        if policy is not None:
            changed |= _apply_subject(policy, entry)
        else:
            model = apps.get_model(entry.model)
            changed |= bool(model._default_manager.filter(pk=entry.pk).delete()[0])
        # 법정 보관 표지 — 이 줄이 보관 행의 만료 파기면 그 표지를 걷고, 정보주체 파기면 줄에 적힌
        # 표지를 되살린다(복원한 DB 에는 없다). 나중 줄의 만료 파기가 다시 걷는다.
        HeldRecord.objects.filter(model_label=entry.model, object_id=entry.pk).delete()
        _hold(entry, only_existing=True)
        if policy is not None:
            PurgedSubject.objects.get_or_create(
                model_label=entry.model,
                object_id=entry.pk,
                defaults={"policy": entry.policy, "action": entry.action},
            )
        PurgeLog.objects.create(
            policy=entry.policy, model_label=entry.model, action=entry.action, count=1, replay=True
        )
        _pend([entry], entry.tenant)
    _drop_files(entry.files)
    return changed


def reapply_purges(entries: Iterable[ledger.Entry], tail: str) -> int:
    """`entries` 를 차례로 다시 적용하고 워터마크를 원장 끝(`tail`)까지 옮긴다. 다시 파기한 건수."""
    count = 0
    for entry in entries:
        count += reapply_entry(entry)
    if tail:
        bump_watermark(tail)
    marker = replay_marker()
    if marker is not None:
        marker.unlink(missing_ok=True)
    return count


# ── 상태 ──────────────────────────────────────────────────────────────────────────


def replay_marker() -> Path | None:
    """복원 스크립트가 세우는 표지 파일(`PRIVACY.PURGE_REPLAY_MARKER`) — 재적용이 끝나면 지운다."""
    raw = access.privacy_settings().get("PURGE_REPLAY_MARKER") or os.environ.get(
        "KIT_PURGE_REPLAY_MARKER", ""
    )
    return Path(str(raw)) if raw else None


def replay_state() -> str:
    """`ok` 또는 까닭 — `/readyz`·`kit_check` 가 본다.

    ① 복원 스크립트의 표지 파일이 있으면 `pending`. ② 보관 정책이 있고 원장이 DB 의 워터마크보다
    더 나가 있으면(백업 복원으로 DB 가 뒤로 갔다) `pending`. 원장을 못 읽으면 `ledger_unavailable`
    (파기가 되돌아왔는지 알 수 없으니 준비 안 됨). ③ 파기는 커밋됐는데 못 지운 파일이 남아 있으면
    `files_pending`(다음 파기 실행·`reapply-purges` 가 다시 지운다)."""
    marker = replay_marker()
    if marker is not None and marker.exists():
        return "pending"
    if not _policies:
        return "ok"
    try:
        tail = slots.ledger.resolve().tail()
    except Exception:
        return "ledger_unavailable"
    mark = PurgeWatermark.objects.filter(name=WATERMARK).first()
    if tail > (mark.entry_id if mark else ""):
        return "pending"
    return "files_pending" if PendingFile.objects.exists() else "ok"


def iter_ledger(since: datetime | None) -> Iterator[ledger.Entry]:
    return slots.ledger.resolve().read(since)


__all__ = [
    "DeleteFiles",
    "DeleteRows",
    "LegalHold",
    "RetentionPolicy",
    "ScrubRows",
    "check_held",
    "due",
    "iter_ledger",
    "parse_period",
    "policies",
    "purge_batch",
    "read_held",
    "reapply_entry",
    "reapply_purges",
    "register",
    "release_holds",
    "replay_state",
    "retry_pending_files",
    "run_policy",
]
