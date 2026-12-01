"""시트 전화 칸 호환 벡터(`spec/vectors/core/compat/phone/sheets.json`) — M0.2 ⑥.

`core.phone` 으로 옮기기 전에 찍은 지금 동작이다. 옮긴 뒤 달라지는 사례는 `after`(바뀐 결과)와
`change`(C7 또는 ⑥ 입구 표 — 명세가 정한 의도한 변경)를 함께 적고, 나머지는 그대로여야 한다.
"""

from __future__ import annotations

from typing import Any

import pytest

from sandcorp_kit.sheets import cells, reader
from sandcorp_kit.sheets.spec import CellError, Column
from tests.vectors import load

SHEETS = load("core/compat/phone/sheets.json")
PHONE = Column("연락처", "phone", "phone")


def _params(items: list[dict[str, Any]]) -> list[Any]:  # Any: pytest.param
    return [pytest.param(item, id=item["name"]) for item in items]


def _expected(case: dict[str, Any]) -> object:
    if "after" in case:
        assert case.get("change"), f"{case['name']}: 바뀐 결과에는 명세 근거(change)가 있어야 한다"
        return case["after"]
    return case["expect"]


@pytest.mark.parametrize("case", _params(SHEETS["import"]))
def test_import_phone_cell(case: dict[str, Any]) -> None:
    try:
        got: dict[str, object] = {"value": reader.parse(PHONE, reader.Raw(case["raw"]))}
    except CellError as error:
        got = {"error": error.code}
    assert got == _expected(case)


@pytest.mark.parametrize("case", _params(SHEETS["export"]))
def test_export_phone_cell(case: dict[str, Any]) -> None:
    assert cells.value(PHONE, case["stored"]) == _expected(case)
