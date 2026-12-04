"""벡터 `sheets/export-cells.json` — 열 타입별 칸 값·수식 방지(xlsx 문자열 칸, CSV `'`)."""

from datetime import datetime
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.sheets import cells
from sandcorp_kit.sheets.export import write_xlsx
from sandcorp_kit.sheets.spec import Column, SheetSpec
from tests.vectors import Case, cases, load

# 칸 규칙만 보는 시트(목록 정의는 아무 모델이나).
LIST = ListSpec(Tenant, fields=["name"])


def _stored(case: Case) -> object:
    raw = case["value"]
    if case["type"] == "datetime":
        return datetime.fromisoformat(raw)
    return raw


def _read(column: Column, stored: object) -> dict[str, str]:
    out = BytesIO()
    write_xlsx(SheetSpec("t", LIST, [column]), [column], iter([(stored,)]), out)
    cell = load_workbook(BytesIO(out.getvalue()))["t"]["A2"]
    value = cell.value
    if value is None:
        return {"kind": "empty", "text": ""}
    if isinstance(value, datetime):
        return {"kind": "datetime", "text": value.strftime("%Y-%m-%d %H:%M")}
    if cell.data_type == "s":
        return {"kind": "string", "text": str(value)}
    assert isinstance(value, int | float | Decimal)
    return {"kind": "number", "text": str(value)}


@pytest.mark.parametrize(
    "case", cases(load("sheets/export-cells.json"), {"type", "value", "choices"})
)
def test_export_cell(case: Case) -> None:
    column = Column("값", "name", case["type"], choices=case.get("choices", {}))
    stored = _stored(case)
    got = {"csv": cells.csv_text(column, stored), "xlsx": _read(column, stored)}
    assert got == case["expect"]
