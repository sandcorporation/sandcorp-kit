"""`core.phone`(M0.2 ⑥) — 벡터 `spec/vectors/core/phone.json` 과 왕복."""

from __future__ import annotations

from typing import Any

import pytest

from sandcorp_kit.core import phone
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.sheets import reader
from sandcorp_kit.sheets.spec import CellError, Column
from tests.vectors import load

VECTOR = load("core/phone.json")
PHONE = Column("연락처", "phone", "phone")


def _params(items: list[dict[str, Any]]) -> list[Any]:  # Any: pytest.param
    return [pytest.param(item, id=item["name"]) for item in items]


def _values(number: phone.PhoneNumber) -> dict[str, object]:
    return {
        "canonical": number.canonical,
        "kind": number.kind,
        "legacy": number.legacy,
        "accept_kind": number.accept_kind,
        "national": number.national(),
        "formatted": number.formatted(),
        "masked": number.masked(),
    }


@pytest.mark.parametrize("case", _params(VECTOR["parse"]))
def test_parse(case: dict[str, Any]) -> None:
    try:
        got: dict[str, object] = _values(phone.parse(case["input"]))
    except phone.InvalidPhone as error:
        assert isinstance(error, Rejected)
        assert error.extra["reason"] == error.reason
        got = {"error": error.code, "reason": error.reason}
    assert got == case["expect"]


@pytest.mark.parametrize(
    "case", _params([c for c in VECTOR["parse"] if "error" not in c["expect"]])
)
def test_round_trip(case: dict[str, Any]) -> None:
    number = phone.parse(case["input"])
    assert phone.PhoneNumber.from_canonical(number.canonical) == number
    assert phone.parse(number.formatted()).canonical == number.canonical
    assert phone.parse(number.national()).canonical == number.canonical


@pytest.mark.parametrize("case", _params(VECTOR["excel"]))
def test_excel_number_cell(case: dict[str, Any]) -> None:
    try:
        got: dict[str, object] = {"value": reader.parse(PHONE, reader.Raw(case["raw"]))}
    except CellError as error:
        got = {"error": error.code}
    assert got == case["expect"]


@pytest.mark.parametrize("case", _params(VECTOR["from_canonical"]))
def test_from_canonical(case: dict[str, Any]) -> None:
    try:
        got: dict[str, object] = {
            "formatted": phone.PhoneNumber.from_canonical(case["stored"]).formatted()
        }
    except phone.InvalidPhone as error:
        got = {"error": error.code}
    assert got == case["expect"]


@pytest.mark.parametrize("case", _params(VECTOR["raw_masked"]))
def test_raw_phone_masks_all_but_last_four(case: dict[str, Any]) -> None:
    raw = phone.RawPhone(case["raw"])
    assert raw.masked() == case["expect"]
    assert str(raw) == case["raw"]


def test_not_mobile_reason_carries_kind() -> None:
    error = phone.InvalidPhone("not_mobile", kind="mobile_legacy")
    assert (error.code, error.extra) == (
        "invalid_phone",
        {"reason": "not_mobile", "kind": "mobile_legacy"},
    )


def test_read_takes_outside_syntax_or_stored_form() -> None:
    """`read` = `parse` 또는 저장 표현 — 대표 번호의 `tel:<숫자>;phone-context=+82` 도 받는다.
    그 밖의 `tel:` URI 는 바깥 문법 오류(`chars`) 그대로."""
    stored = "tel:15881234;phone-context=+82"
    assert phone.read(stored).canonical == stored
    assert phone.read("+821012345678").canonical == "+821012345678"
    with pytest.raises(phone.InvalidPhone) as caught:
        phone.read("tel:+821012345678")
    assert caught.value.reason == "chars"
    with pytest.raises(phone.InvalidPhone) as caught:
        phone.read("tel:15881234;phone-context=example.com")
    assert caught.value.reason == "multiple"
