"""벡터 `sheets/import-cells.json`(칸 읽기)·`sheets/import-files.json`(오류 좌표)."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from sandcorp_kit.sheets import reader
from sandcorp_kit.sheets.spec import CellError, Column
from tests.vectors import VECTORS, Case, cases, load

CELLS = load("sheets/import-cells.json")
FILES = load("sheets/import-files.json")


def _shown(value: object) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


@pytest.mark.parametrize("case", cases(CELLS, {"type", "raw", "formula", "required", "choices"}))
def test_import_cell(case: Case) -> None:
    column = Column(
        "칸",
        "f",
        case["type"],
        required=case.get("required", False),
        choices=case.get("choices", {}),
    )
    raw = reader.Raw(case["raw"], formula=case.get("formula", False))
    with timezone.override(ZoneInfo("Asia/Seoul")):
        try:
            got: dict[str, object] = {"value": _shown(reader.parse(column, raw))}
        except CellError as error:
            got = {"error": error.code}
    assert got == case["expect"]


@pytest.mark.parametrize("case", cases(FILES, {"file", "columns", "key_fields"}))
def test_import_file_errors(case: Case) -> None:
    columns = [
        Column(
            c["header"],
            c["field"],
            c["type"],
            required=c.get("required", False),
            choices=c.get("choices", {}),
        )
        for c in case["columns"]
    ]
    content = (VECTORS / "sheets" / case["file"]).read_bytes()
    sheet = reader.read(content, max_rows=50_000, max_columns=100)
    with timezone.override(ZoneInfo("Asia/Seoul")):
        rows = reader.parse_rows(columns, case["key_fields"], sheet)
    errors = [{"row": e.row, "column": e.column, "code": e.code} for r in rows for e in r.errors]
    invalid = sum(1 for r in rows if r.errors)
    got = {"total": len(rows), "valid": len(rows) - invalid, "invalid": invalid}
    expect = case["expect"]
    assert got == {k: expect[k] for k in ("total", "valid", "invalid")}
    key = lambda e: (e["row"], e["column"], e["code"])  # noqa: E731
    assert sorted(errors, key=key) == sorted(expect["errors"], key=key)
    assert len(errors) == len(expect["errors"])
