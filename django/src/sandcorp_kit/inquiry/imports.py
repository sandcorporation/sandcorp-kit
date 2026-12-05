"""앱 이전 가져오기(spec/modules/inquiry.md 「앱 이전 길」) — 옛 앱의 평문 문의 한 행을 쓴다.

`import_record(principal, record)` 한 곳이 입구다(앱의 일회 명령이 행마다 부른다). 접수(`submit`)와
달리 사건·알림·IP 한도가 없고(옛 문의를 새 접수로 알리지 않는다), 이력의 시각·상태를 **주어진 대로**
한 번에 쓴다 — 전이표를 우회하는 길이라 스코프 `inquiry.import` 와 아래 검사가 대신 지킨다.
어긋난 행은 그 행만 `Rejected`(보정·저장 없음)이고, 호출한 쪽이 사유를 모아 다음 행을 계속한다.
같은 `external_ref` 를 다시 가져오면 새 행 없이 이미 있는 행을 돌려준다(멱등).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import IntegrityError, transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.inquiry.models import SCOPE_IMPORT, Inquiry
from sandcorp_kit.inquiry.service import Clean, Submission, _audit, validate
from sandcorp_kit.inquiry.states import INQUIRIES
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

AUDIT_IMPORTED = "inquiry.imported"
REF_MAX = 191
FUTURE_SLACK = timedelta(minutes=5)  # 옛 서버와 시계가 조금 어긋나도 받는 폭


@dataclass(frozen=True, slots=True)
class ImportedInquiry:
    """옛 문의 한 행. `external_ref` 는 옛 행 번호(테넌트 안 유일), 시각은 시간대가 있는 값."""

    external_ref: str
    name: str
    body: str
    kind: str
    received_at: datetime
    email: str = ""
    phone: str = ""
    contact: str = ""
    status: str = Inquiry.Status.OPEN
    answered_at: datetime | None = None
    closed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Imported:
    """`import_record` 의 결과 — `created` 가 False 면 이미 들어 있던 행이다(건너뜀)."""

    inquiry: Inquiry
    created: bool


def check(record: ImportedInquiry) -> Clean:
    """값·시각·상태 결속 검사 — 틀린 칸을 모두 모아 `Rejected`(`fields`). 값은 고치지 않는다
    (접수와 같은 공백·소문자·전화 표기 정리만 한다). 통과하면 저장할 값을 돌려준다."""
    problems: dict[str, list[str]] = {}
    ref = record.external_ref
    if not isinstance(ref, str) or not ref.strip():
        problems["external_ref"] = ["required"]
    elif len(ref) > REF_MAX:
        problems["external_ref"] = ["too_long"]

    # ① 값 — 접수와 같은 검증. 종류는 비워 두면 안 된다(접수와 달리 첫째로 채우지 않는다).
    if not record.kind.strip():
        problems["kind"] = ["invalid"]
    clean: Clean | None = None
    try:
        clean = validate(
            Submission(
                name=record.name,
                body=record.body,
                email=record.email,
                phone=record.phone,
                contact=record.contact,
                kind=record.kind,
            )
        )
    except Rejected as error:
        for field, codes in (error.fields or {}).items():
            problems.setdefault(field, list(codes))

    # ② 시각 · ③ 상태 결속
    _check_times(record, problems)
    _check_status(record, problems)
    if problems or clean is None:
        raise Rejected("가져올 문의 행이 틀렸다", fields=problems)
    return clean


def _check_times(record: ImportedInquiry, problems: dict[str, list[str]]) -> None:
    stamps = {
        "received_at": record.received_at,
        "answered_at": record.answered_at,
        "closed_at": record.closed_at,
    }
    naive = [name for name, at in stamps.items() if at is not None and at.tzinfo is None]
    for name in naive:  # 시간대 없는 시각은 어느 시각인지 모른다 — 보정하지 않는다
        problems[name] = ["invalid"]
    if "received_at" in naive:
        return
    if record.received_at > now() + FUTURE_SLACK:
        problems["received_at"] = ["future"]
    for name in ("answered_at", "closed_at"):
        at = stamps[name]
        if at is not None and name not in naive and at < record.received_at:
            problems[name] = ["before_received"]
    if (
        record.answered_at is not None
        and record.closed_at is not None
        and "answered_at" not in naive
        and "closed_at" not in naive
        and record.closed_at < record.answered_at
    ):
        problems.setdefault("closed_at", ["before_answered"])


def _check_status(record: ImportedInquiry, problems: dict[str, list[str]]) -> None:
    status = record.status
    if status not in Inquiry.Status.values:
        problems["status"] = ["invalid"]
        return
    if status == Inquiry.Status.OPEN:  # 처리·닫힘 시각이 있으면 열린 문의가 아니다
        if record.answered_at is not None:
            problems.setdefault("answered_at", ["not_allowed"])
        if record.closed_at is not None:
            problems.setdefault("closed_at", ["not_allowed"])
    elif status == Inquiry.Status.ANSWERED:
        if record.answered_at is None:
            problems.setdefault("answered_at", ["required"])
        if record.closed_at is not None:
            problems.setdefault("closed_at", ["not_allowed"])
    elif record.closed_at is None:  # closed — answered_at 은 없어도 된다(처리 없이 닫은 스팸·중복)
        problems.setdefault("closed_at", ["required"])


def import_record(principal: Principal, record: ImportedInquiry) -> Imported:
    """옛 문의 한 행을 가져온다 — 스코프 `inquiry.import`(없으면 403·보안 감사) → 검사(어긋나면
    `Rejected`, 저장 0) → 한 트랜잭션에 저장(이름·이메일·전화·연락처 원문·본문은 봉인) + 감사
    `inquiry.imported` + 접속기록 `import` 한 줄. 사건·알림·한도는 없다.

    같은 테넌트에 같은 `external_ref` 가 이미 있으면(앞 실행·동시 실행) 아무것도 쓰지 않고
    `Imported(created=False)` 로 그 행을 돌려준다. 동시 실행이 겹쳐도 한 행이다."""
    require(principal, SCOPE_IMPORT)
    clean = check(record)
    fresh = Inquiry(
        name=clean.name,
        email=clean.email,
        phone=clean.phone,
        contact=clean.contact,
        body=clean.body,
        kind=clean.kind,
        received_at=record.received_at,
        answered_at=record.answered_at,
        closed_at=record.closed_at,
        external_ref=record.external_ref,
    )
    # 전이표 밖의 새 행 — 선언한 상태(`imported`)만 들어온다.
    INQUIRIES.check_initial(record.status, fresh, imported=True)
    with transaction.atomic():
        # 첫 문장이 INSERT 다 — 앞서 읽으면 MySQL(REPEATABLE READ)의 읽기 스냅샷이 동시에 커밋된
        # 행을 못 본다. 같은 (테넌트, 옛 번호)가 이미 있으면(앞 실행·동시 실행) 상대가 커밋·롤백할
        # 때까지 기다린 뒤 유일 충돌로 끝난다 — 그러면 이미 있는 행을 읽고 건너뛴다.
        try:
            # savepoint — PostgreSQL 은 충돌한 문장이 트랜잭션 전체를 깨뜨린다.
            with transaction.atomic():
                fresh.save(force_insert=True)
        except IntegrityError:
            row = Inquiry.objects.filter(external_ref=record.external_ref).first()
            if row is None:  # 충돌이 옛 번호가 아닌 다른 제약이었다 — 숨기지 않는다
                raise
            return Imported(row, created=False)
        row = fresh
        _audit(AUDIT_IMPORTED, row)
        access.record(
            AccessLog.Action.IMPORT,
            target_type=Inquiry._meta.label,
            target_id=row.pk,
            count=1,
            detail={"source": "import_record"},
            principal=principal,
        )
    return Imported(row, created=True)
