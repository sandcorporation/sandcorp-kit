"""저장값 → 칸 값(spec/modules/sheets.md 「칸 규칙」·「수식 방지」).

- 사용자 값 문자열은 xlsx 에서 언제나 문자열 칸(`data_type='s'`)이다 — 수식 칸을 만들지 않는다.
- CSV 는 `=`·`+`·`-`·`@`·탭·CR 로 시작하는 글자 값 앞에 `'` 를 붙인다. 수 열(int·decimal·money)의
  음수는 수로 쓰므로 붙이지 않는다.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from django.utils import timezone

from sandcorp_kit.core import phone
from sandcorp_kit.sheets.spec import Column

FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
NUMBER_TYPES = frozenset({"int", "decimal", "money"})
NUMBER_FORMATS = {
    "date": "yyyy-mm-dd",
    "datetime": "yyyy-mm-dd hh:mm",
    "money": "#,##0",
    "decimal": "0.##########",
}
TRUE_TEXT, FALSE_TEXT = "예", "아니오"
PLAIN = Column("", "", "text")  # 제목·예시 칸

Cell = str | int | Decimal | date | datetime | None


def _phone(stored: object) -> str:
    """전화 칸(M0.2 ⑥) — 읽히는 번호는 `formatted()`, 옛 값(파싱 안 됨)은 원문 그대로."""
    if isinstance(stored, phone.PhoneNumber):
        return stored.formatted()
    text = str(stored)
    for read in (phone.parse, phone.PhoneNumber.from_canonical):
        try:
            return read(text).formatted()
        except phone.InvalidPhone:
            continue
    return text


def value(column: Column, stored: object) -> Cell:
    """칸에 쓸 값. 날짜·시각은 현재 시간대의 벽시계(엑셀에는 시간대가 없다)."""
    if column.format is not None:
        stored = column.format(stored)
    if stored is None or stored == "":
        return None
    kind = column.type
    if kind == "choice":
        return column.choices.get(str(stored), str(stored))
    if kind == "bool":
        return TRUE_TEXT if stored else FALSE_TEXT
    if kind == "phone":
        return _phone(stored)
    if kind == "datetime" and isinstance(stored, datetime):
        local = timezone.localtime(stored) if timezone.is_aware(stored) else stored
        return local.replace(tzinfo=None, microsecond=0)
    if kind == "date" and isinstance(stored, date):
        return stored
    if kind == "int" and isinstance(stored, int) and not isinstance(stored, bool):
        return stored
    if kind in ("decimal", "money") and isinstance(stored, int | Decimal):
        return Decimal(stored)
    return str(stored)


def guard_csv(text: str) -> str:
    return f"'{text}" if text.startswith(FORMULA_START) else text


def csv_text(column: Column, stored: object) -> str:
    cell = value(column, stored)
    if cell is None:
        return ""
    if isinstance(cell, datetime):
        return cell.strftime("%Y-%m-%d %H:%M")
    if isinstance(cell, date):
        return cell.isoformat()
    if isinstance(cell, int | Decimal):
        return str(cell)
    return guard_csv(cell)
