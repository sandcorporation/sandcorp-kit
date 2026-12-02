"""문서 템플릿 필터 — 금액·합계·파일 주소. 엔진의 builtins 로 올라 있어 `{% load %}` 가 필요 없다.

입력이 기대한 모양이 아니면 빈 문자열을 낸다(문서가 깨지지 않게, 값은 오류에 싣지 않는다).
"""

from __future__ import annotations

import re

from django import template

register = template.Library()
_FILE_ID = re.compile(r"[0-9A-Z]{26}")


def _int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


@register.filter
def won(value: object) -> str:
    """정수 금액 → `1,234원`. 정수가 아니면 빈 문자열."""
    amount = _int(value)
    return "" if amount is None else f"{amount:,}원"


@register.filter
def count(value: object) -> str:
    """정수 → `1,234`."""
    amount = _int(value)
    return "" if amount is None else f"{amount:,}"


@register.filter
def line_total(item: object) -> int | str:
    """`{qty, unit_price}` → 수량 × 단가. 정수가 아니면 빈 문자열."""
    if not isinstance(item, dict):
        return ""
    qty, price = _int(item.get("qty")), _int(item.get("unit_price"))
    return "" if qty is None or price is None else qty * price


@register.filter
def lines_total(items: object) -> int | str:
    """`[{qty, unit_price}, …]` 의 합계."""
    if not isinstance(items, list):
        return ""
    total = 0
    for item in items:
        value = line_total(item)
        if not isinstance(value, int):
            return ""
        total += value
    return total


@register.filter
def sum_of(items: object, name: str) -> int | str:
    """`[{<name>: 정수}, …]` 의 `name` 합계."""
    if not isinstance(items, list):
        return ""
    total = 0
    for item in items:
        value = _int(item.get(name)) if isinstance(item, dict) else None
        if value is None:
            return ""
        total += value
    return total


@register.filter
def kit_file(value: object) -> str:
    """`StoredFile` id → `kit-file:<id>`(`<img src="{{ data.logo|kit_file }}">`). 모양이 틀리면 빈
    문자열 — 빈 `src` 는 자원 요청이 되지 않는다. 바이트는 발행할 때 부모가 줄 것만 자식이 푼다."""
    return f"kit-file:{value}" if isinstance(value, str) and _FILE_ID.fullmatch(value) else ""
