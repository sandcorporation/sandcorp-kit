"""옛 문의 표 → 문의함 이전(spec/modules/inquiry.md 「앱 이전 길」) — 앱 쪽 일회 이전의 견본.

옛 앱은 문의를 평문 열(`LegacyInquiry`)로 갖고 있다. 이 모듈은 행마다 `import_record` 를 부를 뿐
검사·봉인·멱등(`external_ref` = 옛 행 번호)은 키트가 한다. 어긋난 행은 그 행만 보고서에 담고
나머지는 계속한다(고친 뒤 다시 돌린다 — 이미 들어간 행은 건너뛴다).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from booking.models import LegacyInquiry
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.inquiry.imports import ImportedInquiry, import_record
from sandcorp_kit.inquiry.models import Inquiry

# 옛 분류 → 문의함 종류(`INQUIRY["KINDS"]` 에 선언). 표에 없는 분류는 그대로 넘겨 키트가 거부한다.
KINDS = {"일반": "general", "수강": "enrollment", "결제": "payment", "시간표": "schedule"}


@dataclass
class Report:
    imported: int = 0
    skipped: int = 0
    rejected: dict[str, dict[str, list[str]]] = field(
        default_factory=dict
    )  # 옛 행 번호 → 칸별 사유


def to_record(row: LegacyInquiry) -> ImportedInquiry:
    """옛 행 하나를 가져오기 입력으로 — 처리 시각(`handled_at`)이 있으면 `answered`."""
    answered = row.handled_at is not None
    return ImportedInquiry(
        external_ref=str(row.pk),
        name=row.name,
        email=row.email,
        phone=row.phone,
        contact=row.contact,
        kind=KINDS.get(row.category, row.category),
        body=row.message,
        received_at=row.created_at,
        status=Inquiry.Status.ANSWERED if answered else Inquiry.Status.OPEN,
        answered_at=row.handled_at,
    )


def run(principal: Principal) -> Report:
    """문맥 테넌트로 옛 표 전체를 가져온다. 다시 돌려도 새 행은 없다."""
    report = Report()
    for row in LegacyInquiry.objects.order_by("pk"):
        try:
            outcome = import_record(principal, to_record(row))
        except Rejected as error:  # 이 행만 — 보정·저장 없이 사유를 모으고 계속
            report.rejected[str(row.pk)] = error.fields
            continue
        if outcome.created:
            report.imported += 1
        else:
            report.skipped += 1
    return report
