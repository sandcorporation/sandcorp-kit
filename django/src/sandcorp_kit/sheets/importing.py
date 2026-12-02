"""가져오기 서비스 — 올리기·미리보기·확정·오류 파일·보관(spec/modules/sheets.md 「가져오기」).

- 올리기는 `sheets.import` 스코프. 파일 한도는 파싱 전에 거부하고(`reader.read`), 미리보기는
  줄 오류와 DB 검사(`exists`·`forbidden`, 참조 `not_found` 는 열의 `parse` 훅)를 같이 낸다.
- 확정은 `ImportJob` 행을 `FOR UPDATE` 로 잠가 uploaded·validated(또는 임대가 끝난
  committing) → committing 으로 바꿔 커밋한 뒤, 한 트랜잭션 안에서 **전부 다시 검증**하고
  `save_row` 로 줄을 저장한다. 줄 저장은 주체 `via=import`, 감사 `meta.import_job`.
- 같은 (테넌트, 파일 해시) 는 한 번만 확정된다(`committed_hash` 유일 제약).
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal

from django.db import IntegrityError, models, transaction
from django.db.models import Q
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell

from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.security import deny
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import Conflict, InsufficientScope, NotFound, Rejected
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.fields import pii_policy
from sandcorp_kit.core.lease import held as lease_held
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.core.transitions import DONE, FAILED, LEASED, NOW, OPEN, Edge, StateMachine
from sandcorp_kit.perm.check import check, require
from sandcorp_kit.sheets import reader
from sandcorp_kit.sheets.models import ImportJob
from sandcorp_kit.sheets.reader import ParsedRow, RowError
from sandcorp_kit.sheets.signals import import_committed
from sandcorp_kit.sheets.spec import CellError, Column, SheetSpec

IMPORT_SCOPE = "sheets.import"
COMMIT_LEASE = timedelta(minutes=10)
DEFAULT_RETENTION_DAYS = 7
ERROR_HEADER = "오류"
CommitMode = Literal["all_or_nothing", "valid_only"]
COMMIT_MODES: tuple[CommitMode, ...] = ("all_or_nothing", "valid_only")
Status = ImportJob.Status


class ImportState(Conflict):
    """확정할 수 없는 상태(다른 확정이 진행 중·이미 확정·만료)."""

    code = "import_state"
    status = 409


class AlreadyImported(Conflict):
    """같은 테넌트에서 같은 파일(해시)이 이미 확정됐다."""

    code = "already_imported"
    status = 409


class RevalidationFailed(Conflict):
    """확정 때 다시 검증한 결과가 미리보기와 다르고 all_or_nothing 이라 거부했다."""

    code = "revalidation_failed"
    status = 409


class ImportInvalid(Rejected):
    """미리보기 그대로 오류 줄이 있어 all_or_nothing 확정을 거부했다."""

    code = "import_invalid"
    status = 400


# 상태 전이표(M0.2 ②). 임대(`locked_until`·`COMMIT_LEASE`·회수 식·주인 표지 `claims`)는
# `_claim`·`_mine` 이 소유한다. `finish`·`revert`·`fail` 은 committing 에서만, 주인 조건
# guard 와 함께(E3 #82).
_LEASE_OVER = ~Q(status=Status.COMMITTING) | Q(locked_until__isnull=True) | Q(locked_until__lte=NOW)
IMPORT = StateMachine(
    ImportJob,
    error=ImportState,
    kinds={
        Status.UPLOADED: OPEN,
        Status.VALIDATED: OPEN,
        Status.COMMITTING: LEASED,
        Status.COMMITTED: DONE,
        Status.FAILED: FAILED,
        Status.EXPIRED: FAILED,
    },
    initial={Status.VALIDATED},
    edges={
        # 확정 잡기 — 지금 `_claim` 식 그대로(committing 은 임대 만료일 때만).
        "commit": Edge(
            {Status.UPLOADED, Status.VALIDATED, Status.COMMITTING},
            Status.COMMITTING,
            where=_LEASE_OVER,
        ),
        "finish": Edge({Status.COMMITTING}, Status.COMMITTED),
        "revert": Edge({Status.COMMITTING}, Status.VALIDATED),
        "fail": Edge({Status.COMMITTING}, Status.FAILED),
        # `purge_expired` — guard 는 읽은 상태·주인 표지(그사이 확정이 잡았으면 0행). 임대가
        # 살아 있는 committing 은 `where` 가 막고, 임대가 끝난 committing(확정이 죽은 채 남음)은
        # 보관 기간이 지나면 만료한다.
        "expire": Edge(
            {Status.UPLOADED, Status.VALIDATED, Status.COMMITTING},
            Status.EXPIRED,
            where=_LEASE_OVER,
        ),
    },
)
_RELEASE: dict[str, str] = {Status.VALIDATED: "revert", Status.FAILED: "fail"}


@dataclass(slots=True)
class Checked:
    row: ParsedRow
    existing: models.Model | None = None


def retention() -> timedelta:
    sheets = kit_settings().get("SHEETS", {})
    days = (
        sheets.get("IMPORT_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)
        if isinstance(sheets, dict)
        else DEFAULT_RETENTION_DAYS
    )
    return timedelta(days=int(days))


def _who(principal: Principal) -> str:
    return principal.user_id or f"{principal.iss} {principal.sub}"


# --- 검증 ---


def _validate(
    spec: SheetSpec, principal: Principal, sheet: reader.Sheet, *, lock: bool
) -> list[Checked]:
    """줄 오류 + DB 검사. `lock` 이면 기존 행을 `FOR UPDATE` 로 잡는다(확정 트랜잭션)."""
    checked = [Checked(row) for row in reader.parse_rows(spec.columns, spec.key_fields, sheet)]
    kinds = _mask_columns(spec, checked)
    manager = spec.model._default_manager
    for item in checked:
        row = item.row
        if row.errors:
            continue
        first = spec.column(spec.key_fields[0]) if spec.key_fields else spec.columns[0]
        if spec.key_fields:
            found = manager.filter(**{k: row.values[k] for k in spec.key_fields})
            if lock:
                found = found.select_for_update()
            item.existing = found.first()
            if item.existing is not None and spec.mode == "create":
                row.errors.append(_row_error(row, first, CellError("exists", "이미 있다")))
                continue
        if spec.write_scope and not check(principal, spec.write_scope, item.existing):
            row.errors.append(_row_error(row, first, CellError("forbidden", "권한이 없다")))
    _mask_error_values(checked, kinds)
    return checked


def _pii_columns(spec: SheetSpec) -> dict[str, str]:
    """열 제목 → 개인정보 종류. privacy 앱이 없으면 비어 있다."""
    kinds = spec.list_spec.pii_paths(c.field for c in spec.columns)
    return {spec.column(field).header: kind for field, kind in kinds.items()}


def _mask_columns(spec: SheetSpec, checked: Sequence[Checked]) -> dict[str, str]:
    """마스킹한 값을 되올린 칸(`*` 가 든 개인정보 칸)을 `masked_value` 로 거부한다 — 내려받은
    마스킹 파일을 그대로 올려 원문을 덮어쓰지 못하게."""
    policy = pii_policy()
    kinds = _pii_columns(spec)
    if policy is None or not kinds:
        return {}
    for item in checked:
        for column in spec.columns:
            if column.header not in kinds:
                continue
            value = item.row.values.get(column.field)
            if isinstance(value, str) and policy.is_masked(value):
                item.row.errors.append(
                    _row_error(item.row, column, CellError("masked_value", "마스킹된 값이다"))
                )
    return kinds


def _log_access(principal: Principal, spec: SheetSpec, action: str, count: int) -> None:
    """개인정보 열이 든 파일을 내려받거나 들여왔다 — 접속기록(privacy 앱이 있을 때)."""
    policy = pii_policy()
    fields = spec.list_spec.pii_paths(c.field for c in spec.visible_columns(principal.scopes))
    if policy is not None and fields:
        policy.on_export(
            principal,
            spec.model,
            count=count,
            fields=list(fields),
            reveal=False,
            reason=None,
            action=action,
        )


def _mask_error_values(checked: Sequence[Checked], kinds: dict[str, str]) -> None:
    """오류의 `value`(올린 칸 원문)가 개인정보 칸이면 마스킹해 둔다 — 작업 JSON·DB 에 원문 없음."""
    policy = pii_policy()
    if policy is None or not kinds:
        return
    for item in checked:
        item.row.errors = [
            replace(e, value=str(policy.mask(kinds[e.column], e.value)))
            if e.column in kinds and e.value
            else e
            for e in item.row.errors
        ]


def _row_error(row: ParsedRow, column: Column, error: CellError) -> RowError:
    return reader.row_error(row.number, column, error, row.values.get(column.field))


def _errors(checked: Sequence[Checked]) -> list[dict[str, object]]:
    return [e.as_dict() for c in checked for e in c.row.errors]


def _count(job: ImportJob, checked: Sequence[Checked]) -> None:
    job.total = len(checked)
    job.invalid = sum(1 for c in checked if c.row.errors)
    job.valid = job.total - job.invalid
    job.errors = _errors(checked)


# --- 올리기·미리보기 ---


def upload(principal: Principal, spec: SheetSpec, file_name: str, content: bytes) -> ImportJob:
    """파일을 받아 미리보기까지 한다(→ validated). 한도 위반은 작업을 만들지 않고 거부."""
    require(principal, IMPORT_SCOPE)
    sheet = reader.read(content, max_rows=spec.max_rows, max_columns=spec.max_columns)
    job = ImportJob(
        spec_key=spec.key,
        file_name=file_name[:255],
        file_hash=hashlib.sha256(content).hexdigest(),
        content=content,
        created_by=_who(principal),
    )
    checked = _validate(spec, principal, sheet, lock=False)  # 제목 오류면 작업을 만들지 않는다
    _count(job, checked)
    IMPORT.check_initial(Status.VALIDATED, job)
    job.save(force_insert=True)
    return job


def get_job(principal: Principal, job_id: str) -> ImportJob:
    """올린 사람 또는 `sheets.import` 보유자만. 다른 테넌트의 작업은 없는 것과 같다."""
    job = ImportJob.objects.filter(pk=job_id).first()
    if job is None:
        raise NotFound("가져오기 작업이 없다")
    if job.created_by != _who(principal) and not has_scope(principal.scopes, IMPORT_SCOPE):
        raise deny(IMPORT_SCOPE, target=job)
    return job


# --- 확정 ---


def _claim(job_id: str) -> ImportJob:
    with transaction.atomic():
        job = ImportJob.objects.select_for_update().filter(pk=job_id).first()
        if job is None:
            raise NotFound("가져오기 작업이 없다")
        at = now()
        lease_over = job.status == Status.COMMITTING and (
            job.locked_until is None or job.locked_until <= at
        )
        if job.status not in (Status.UPLOADED, Status.VALIDATED) and not lease_over:
            raise ImportState(f"확정할 수 없는 상태다: {job.status}")
        if (
            ImportJob.objects.filter(file_hash=job.file_hash, committed_hash__isnull=False)
            .exclude(pk=job.pk)
            .exists()
        ):
            raise AlreadyImported("같은 파일을 이미 확정했다")
        # 행 잠금 아래라 guard(읽은 상태)는 늘 참이다. 잡을 때마다 주인 표지를 올린다.
        lease = at + COMMIT_LEASE
        claims = job.claims + 1
        IMPORT.transition(
            ImportJob.objects,
            job.pk,
            "commit",
            guard=Q(status=job.status),
            locked_until=lease,
            claims=claims,
        )
        IMPORT.mirror(job, "commit", locked_until=lease, claims=claims)
        return job


def _mine(job: ImportJob) -> Q:
    """확정 주인 조건 — 잡을 때의 표지 AND 임대가 살아 있음. 다시 잡기가 `locked_until <= now` 라
    그 여집합 `> now` 다(정각에는 다른 확정이 잡을 수 있다 — `strict`). `now` 는 쓰는 순간."""
    return lease_held(Q(claims=job.claims), strict=True)


class _Lost(Exception):
    """끝 쓰기가 0행 — 임대가 끝났거나 다른 확정이 다시 잡았다. 줄 저장까지 롤백한다."""


def _lease_lost() -> ImportState:
    return ImportState("확정 임대가 끝났다 — 다른 확정이 이어받는다")


class _Rejected(Exception):
    def __init__(self, checked: Sequence[Checked], changed: bool) -> None:
        self.checked = checked
        self.changed = changed


@contextmanager
def _as_import(principal: Principal, job: ImportJob) -> Iterator[Principal]:
    """줄 저장의 주체는 `via=import`, 감사 기록마다 `meta.import_job`."""
    importer = replace(principal, via="import")
    ctx = current_audit_context()
    with audit_context(
        importer,
        inherit=ctx,
        meta={"import_job": job.pk},
    ):
        yield importer


def _save(spec: SheetSpec, importer: Principal, item: Checked) -> None:
    """줄 하나를 savepoint 안에서 저장. 실패는 그 줄의 오류로 바꾼다."""
    assert spec.save_row is not None
    row = item.row
    first = spec.column(spec.key_fields[0]) if spec.key_fields else spec.columns[0]
    try:
        with transaction.atomic():
            spec.save_row(importer, row.values, item.existing)
    except CellError as error:
        row.errors.append(_row_error(row, first, error))
    except InsufficientScope:
        row.errors.append(_row_error(row, first, CellError("forbidden", "권한이 없다")))
    except NotFound:
        row.errors.append(_row_error(row, first, CellError("not_found", "참조 대상이 없다")))
    except IntegrityError:
        # 동시 가져오기가 같은 key 를 먼저 만들었다(유일 제약).
        row.errors.append(_row_error(row, first, CellError("exists", "이미 있다")))


def commit(
    principal: Principal, spec: SheetSpec, job_id: str, mode: CommitMode = "all_or_nothing"
) -> ImportJob:
    require(principal, IMPORT_SCOPE)
    job = _claim(job_id)
    preview = (job.total, job.valid, job.invalid)
    try:
        with transaction.atomic(), _as_import(principal, job) as importer:
            sheet = reader.read(
                bytes(job.content), max_rows=spec.max_rows, max_columns=spec.max_columns
            )
            checked = _validate(spec, principal, sheet, lock=True)
            invalid = sum(1 for c in checked if c.row.errors)
            changed = (len(checked), len(checked) - invalid, invalid) != preview
            if mode == "all_or_nothing" and invalid:
                raise _Rejected(checked, changed)
            for item in checked:
                if item.row.errors:
                    continue
                _save(spec, importer, item)
                if item.row.errors and mode == "all_or_nothing":
                    raise _Rejected(checked, True)
            _count(job, checked)
            job.commit_mode = mode
            job.committed_at = now()
            job.committed_hash = job.file_hash
            job.locked_until = None
            try:
                with transaction.atomic():
                    done = IMPORT.transition(
                        ImportJob.objects, job.pk, "finish", guard=_mine(job), **_saved(job)
                    )
            except IntegrityError as error:
                raise AlreadyImported("같은 파일을 이미 확정했다") from error
            if not done:
                raise _Lost
            _log_access(principal, spec, "import", job.valid)
            IMPORT.mirror(job, "finish")
            emit(
                "sheets.import.committed",
                payload={"job": job.pk},
                aggregate=job,
                actor=importer,
                signal=import_committed,
                sender=ImportJob,
                signal_kwargs={"job": job, "spec": spec, "principal": importer},
            )
    except _Lost:
        raise _lease_lost() from None
    except _Rejected as rejected:
        _count(job, rejected.checked)
        _release(job, Status.VALIDATED)
        if rejected.changed:
            raise RevalidationFailed(
                f"다시 검증한 결과가 미리보기와 다르다(정상 {job.valid}·오류 {job.invalid})"
            ) from None
        raise ImportInvalid(f"오류 줄이 {job.invalid}개 있다") from None
    except AlreadyImported:
        job.total, job.valid, job.invalid = preview
        _release(job, Status.VALIDATED)
        raise
    except Exception as error:
        job.total, job.valid, job.invalid = preview
        job.error = f"{type(error).__name__}: {error}"[:2000]
        _release(job, Status.FAILED)
        raise
    return job


def _saved(job: ImportJob) -> dict[str, Any]:  # Any: transition(**fields) 의 guard 와 겹치지 않게
    """`job.save()` 가 쓰던 칸 전부(PK·상태·테넌트 밖) — `finish` 는 지금 전체 저장 그대로."""
    return {
        f.attname: getattr(job, f.attname)
        for f in ImportJob._meta.concrete_fields
        if not f.primary_key and f.name not in ("status", "tenant")
    }


def _release(job: ImportJob, status: str) -> None:
    """확정을 놓는다 — 주인일 때만. 아니면(임대 만료·다시 잡힘) 아무것도 쓰지 않고 `import_state`
    — 만료된 행은 다음 확정이 다시 잡는다(E3 #82)."""
    edge = _RELEASE[status]
    changed = IMPORT.transition(
        ImportJob.objects,
        job.pk,
        edge,
        guard=_mine(job),
        locked_until=None,
        total=job.total,
        valid=job.valid,
        invalid=job.invalid,
        errors=job.errors,
        error=job.error,
        committed_hash=None,
    )
    if not changed:
        raise _lease_lost()
    IMPORT.mirror(job, edge, locked_until=None, committed_hash=None)


# --- 출구(작업 JSON·미리보기·오류 파일)의 필드 공개 ---


def _sees_values(principal: Principal, spec: SheetSpec, job: ImportJob) -> bool:
    """줄 값을 볼 수 있나 — 올린 사람, 또는 대상 쓰기 권한(`write_scope`) 보유자."""
    if job.created_by == _who(principal) or not spec.write_scope:
        return True
    return bool(check(principal, spec.write_scope, None))


def job_errors(principal: Principal, spec: SheetSpec, job: ImportJob) -> list[dict[str, object]]:
    """보는 사람 몫의 `errors` — 읽을 수 없는 열(내보내기 `visible_columns` 와 같은 필드 공개)과
    줄 값을 볼 수 없는 사람에게는 `value` 를 비운다."""
    visible = {c.header for c in spec.visible_columns(principal.scopes)}
    values = _sees_values(principal, spec, job)
    shown: list[dict[str, object]] = []
    for error in job.errors:
        if isinstance(error, dict):
            item = dict(error)
            if not values or item.get("column") not in visible:
                item["value"] = ""
            shown.append(item)
    return shown


# --- 오류 파일·보관 ---


def error_file(principal: Principal, spec: SheetSpec, job_id: str) -> bytes:
    """원본 + 「오류」 열 xlsx. 올린 사람, 또는 `sheets.import` 와 대상 쓰기 권한을 함께 가진 사람만
    (그 밖 403). 보는 사람이 읽을 수 없는 열(필드 공개)과 시트 밖 열은 뺀다."""
    job = get_job(principal, job_id)
    if not _sees_values(principal, spec, job):
        raise deny(spec.write_scope, target=job)
    if job.purged_at is not None:
        raise NotFound("보관 기간이 지나 파일을 지웠다")
    sheet = reader.read(bytes(job.content), max_rows=spec.max_rows, max_columns=spec.max_columns)
    _log_access(principal, spec, "download", len(sheet.rows))
    visible = {c.header for c in spec.visible_columns(principal.scopes)}
    keep = [i for i, h in enumerate(sheet.headers) if h in visible]
    kinds = _pii_columns(spec)
    policy = pii_policy()
    by_row: dict[int, list[str]] = {}
    for error in job.errors:
        if isinstance(error, dict):
            line = f"{error.get('column')}: {error.get('message')}"
            by_row.setdefault(int(str(error.get("row", 0))), []).append(line)
    book = Workbook(write_only=True)
    out = book.create_sheet((spec.title or spec.key)[:31])
    width = len(sheet.headers)

    def cell(value: object) -> Cell:
        if value is None or isinstance(value, str):
            text = ILLEGAL_CHARACTERS_RE.sub("", value or "")
            made = WriteOnlyCell(out, value=text)
            made.data_type = "s"  # 원본의 `=…`·수식도 글자 칸으로(수식 방지)
            return made
        return WriteOnlyCell(out, value=value)  # type: ignore[arg-type]  # 수·날짜

    out.append([cell(h) for h in [*(sheet.headers[i] for i in keep), ERROR_HEADER]])
    for number, raws in sheet.rows:
        values = [r.value for r in raws[:width]] + [None] * (width - len(raws))
        values = [str(v) if r_formula else v for v, r_formula in _with_formula(values, raws)]
        kept = [
            policy.mask(kinds[sheet.headers[i]], values[i])
            if policy is not None and sheet.headers[i] in kinds
            else values[i]
            for i in keep
        ]
        out.append([cell(v) for v in [*kept, "; ".join(by_row.get(number, []))]])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _with_formula(
    values: list[object], raws: Sequence[reader.Raw]
) -> Iterator[tuple[object, bool]]:
    for index, value in enumerate(values):
        yield value, index < len(raws) and raws[index].formula


def purge_expired() -> int:
    """문맥 테넌트에서 보관 기간이 지난 작업의 파일을 지운다. 확정 전 작업·임대가 끝난 committing 은
    expired(임대가 살아 있는 committing 은 건너뜀)."""
    at = now()
    old = ImportJob.objects.filter(created_at__lt=at - retention(), purged_at__isnull=True)
    count = 0
    for job in old:
        if job.status in (Status.UPLOADED, Status.VALIDATED, Status.COMMITTING):
            # guard 는 읽은 상태·표지 — 그사이 확정이 잡았으면 0행, 임대가 살아 있는 committing
            # 도 `where` 로 0행이라 건너뛴다(E3 #82).
            if not IMPORT.transition(
                ImportJob.objects,
                job.pk,
                "expire",
                guard=Q(status=job.status, claims=job.claims),
                content=b"",
                purged_at=at,
            ):
                continue
        else:  # 끝 상태는 상태를 바꾸지 않고 내용만 지운다
            job.content = b""
            job.purged_at = at
            job.save(update_fields=["content", "purged_at"])
        count += 1
    return count
