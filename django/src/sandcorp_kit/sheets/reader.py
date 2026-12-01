"""가져오기 읽기 — 자원 제한·칸 읽기·줄 오류(spec/modules/sheets.md 「가져오기」). DB 없음.

- 파일 크기·압축 해제 합계·항목 수는 openpyxl 이 열기 전에, 시트 수·행·열 수는 값을 읽기 전에
  거부한다. 파싱은 `read_only=True`.
- 칸 값은 `cells.value` 의 역이다 — 내보낸 파일을 그대로 가져오면 같은 저장값이 나온다.
- 수식 칸은 계산하지 않고 `invalid_type`(문자열 칸 `=1+1` 은 그대로 글자).
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

from sandcorp_kit.core import phone
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.sheets import cells
from sandcorp_kit.sheets.spec import CellError, Column

MAX_BYTES = 10 * 1024 * 1024
MAX_UNZIPPED = 100 * 1024 * 1024
MAX_ENTRIES = 10_000
TRUE_WORDS = frozenset({cells.TRUE_TEXT, "Y", "y", "O", "true", "TRUE", "True", "1"})
FALSE_WORDS = frozenset({cells.FALSE_TEXT, "N", "n", "X", "false", "FALSE", "False", "0"})
_INT = re.compile(r"-?\d{1,3}(,\d{3})+|-?\d+")
_DATETIME_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M")


class FileTooLarge(Rejected):
    """올린 파일·압축 해제 합계·항목 수가 한도를 넘었다(파싱 전 거부)."""

    code = "file_too_large"
    status = 413


class TooManyRows(Rejected):
    """행(제목 줄 빼고)·열 수가 시트 한도를 넘었다(값을 읽기 전 거부)."""

    code = "too_many_rows"
    status = 413


class InvalidFile(Rejected):
    """xlsx 가 아니거나 시트가 하나가 아니거나 필수 제목이 없다."""

    code = "invalid_file"
    status = 400


@dataclass(frozen=True, slots=True)
class Raw:
    value: object
    formula: bool = False


@dataclass(frozen=True, slots=True)
class Sheet:
    headers: list[str]
    # (엑셀 표시 행 번호, 칸들). 값이 하나도 없는 줄은 뺀다.
    rows: list[tuple[int, list[Raw]]]


@dataclass(frozen=True, slots=True)
class RowError:
    row: int
    column: str
    code: str
    message: str
    value: str

    def as_dict(self) -> dict[str, object]:
        return {
            "row": self.row,
            "column": self.column,
            "code": self.code,
            "message": self.message,
            "value": self.value,
        }


@dataclass(slots=True)
class ParsedRow:
    number: int
    # 파일에 있는 열만(열 field → 저장값).
    values: dict[str, object]
    errors: list[RowError] = field(default_factory=list)


# --- 파일 ---


def read(content: bytes, *, max_rows: int, max_columns: int, max_bytes: int = MAX_BYTES) -> Sheet:
    if len(content) > max_bytes:
        raise FileTooLarge(f"파일은 {max_bytes // (1024 * 1024)}MB 까지")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as error:
        raise InvalidFile("xlsx 파일이 아니다") from error
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNZIPPED:
            raise FileTooLarge("압축을 풀면 한도를 넘는다")
    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    except Exception as error:  # openpyxl 은 깨진 파일마다 다른 오류를 낸다
        raise InvalidFile("xlsx 파일을 읽을 수 없다") from error
    try:
        if len(book.worksheets) != 1:
            raise InvalidFile("시트는 하나여야 한다")
        sheet = book.worksheets[0]
        # 선언된 크기(dimension)로 먼저 거른다. 선언이 거짓이어도 아래에서 세며 끊는다.
        declared_rows, declared_columns = sheet.max_row or 0, sheet.max_column or 0
        if declared_rows - 1 > max_rows or declared_columns > max_columns:
            raise TooManyRows(f"행 {max_rows:,}·열 {max_columns} 까지")
        return _collect(_rows(sheet.iter_rows()), max_rows, max_columns)
    finally:
        book.close()


def _rows(rows: Iterator[tuple[object, ...]]) -> Iterator[list[Raw]]:
    for row in rows:
        yield [Raw(getattr(c, "value", None), getattr(c, "data_type", "") == "f") for c in row]


def _collect(rows: Iterator[list[Raw]], max_rows: int, max_columns: int) -> Sheet:
    first = next(rows, None)
    if first is None:
        raise InvalidFile("제목 줄이 없다")
    while first and first[-1].value in (None, ""):
        first.pop()
    if len(first) > max_columns:
        raise TooManyRows(f"열 {max_columns} 까지")
    headers = ["" if c.value is None else str(c.value).strip() for c in first]
    found: list[tuple[int, list[Raw]]] = []
    for number, row in enumerate(rows, start=2):
        if all(c.value is None or (isinstance(c.value, str) and not c.value.strip()) for c in row):
            continue
        if len(found) >= max_rows:
            raise TooManyRows(f"행 {max_rows:,} 까지")
        found.append((number, row))
    return Sheet(headers, found)


# --- 칸 ---


def parse(column: Column, raw: Raw) -> object:
    """칸 하나 → 저장값. 빈 칸은 None(필수면 `required`)."""
    if raw.formula:
        raise CellError("invalid_type", "수식은 읽지 않는다")
    value = raw.value.strip() if isinstance(raw.value, str) else raw.value
    if value is None or value == "":
        if column.required:
            raise CellError("required", "필수 칸이 비었다")
        return None
    typed = _typed(column, value)
    return typed if column.parse is None else column.parse(typed)


def _typed(column: Column, value: object) -> object:
    kind = column.type
    if kind in ("text", "email"):
        text = _text(value)
        if kind == "email":
            try:
                validate_email(text)
            except ValidationError as error:
                raise CellError("invalid_type", "메일 주소가 아니다") from error
        return text
    if kind == "int":
        number = _number(value)
        if number is None or number != number.to_integral_value():
            raise CellError("invalid_type", "정수가 아니다")
        return int(number)
    if kind in ("decimal", "money"):
        number = _number(value, money=kind == "money")
        if number is None:
            raise CellError("invalid_type", "수가 아니다")
        return number
    if kind == "date":
        return _date(value)
    if kind == "datetime":
        return _datetime(value)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        text = _text(value)
        if text in TRUE_WORDS:
            return True
        if text in FALSE_WORDS:
            return False
        raise CellError("invalid_choice", f"{cells.TRUE_TEXT}·{cells.FALSE_TEXT} 중 하나")
    if kind == "choice":
        text = _text(value)
        by_label = {label: stored for stored, label in column.choices.items()}
        if text in by_label:
            return by_label[text]
        if text in column.choices:
            return text
        raise CellError("invalid_choice", "선택지에 없다")
    if kind == "phone":
        return _phone(value)
    raise CellError("invalid_type", f"모르는 열 타입 {kind}")


def _text(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value).strip()


def _number(value: object, *, money: bool = False) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    if not isinstance(value, str):
        return None
    text = value.replace(" ", "")
    if money:
        text = text.removesuffix("원").removeprefix("₩")
    if not _INT.fullmatch(text.split(".", 1)[0] or "0"):
        return None
    try:
        number = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _excel_serial(value: object) -> datetime | None:
    if isinstance(value, int | float) and not isinstance(value, bool) and 0 < value < 2958466:
        converted = from_excel(value)
        return converted if isinstance(converted, datetime) else None
    return None


def _date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    serial = _excel_serial(value)
    if serial is not None:
        return serial.date()
    try:
        return date.fromisoformat(_text(value).replace(".", "-").replace("/", "-"))
    except ValueError as error:
        raise CellError("invalid_type", "날짜가 아니다(2026-03-05)") from error


def _datetime(value: object) -> datetime:
    """시간대 없는 벽시계 → 현재 시간대. 시간대가 있는 값은 그대로."""
    naive: datetime | None = None
    if isinstance(value, datetime):
        naive = value
    elif isinstance(value, date):
        naive = datetime.combine(value, time())
    else:
        naive = _excel_serial(value)
    if naive is None:
        text = _text(value)
        for pattern in _DATETIME_FORMATS:
            try:
                naive = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
    if naive is None:
        raise CellError("invalid_type", "일시가 아니다(2026-03-05 18:00)")
    if timezone.is_aware(naive):
        return naive
    return timezone.make_aware(naive.replace(microsecond=0), timezone.get_current_timezone())


def _phone(value: object) -> str:
    """전화 칸(M0.2 ⑥) — `core.phone.parse` 로 읽어 `formatted()`(지금 저장 모양).

    `PhoneNumberField` 로 저장하면 필드가 같은 값을 `canonical` 로 바꾼다.
    """
    try:
        return phone.parse(_phone_text(value)).formatted()
    except phone.InvalidPhone as error:
        raise CellError("invalid_phone", str(error)) from error


def _phone_text(value: object) -> str:
    """엑셀 숫자 보정 — 정수 칸 9–10자리이고 앞이 1·2–6·70 이면 빠진 앞 0 을 붙인다."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return _text(value)
    if isinstance(value, float) and not value.is_integer():
        return str(value)
    digits = str(int(value))
    if len(digits) in (9, 10) and (digits[0] in "123456" or digits.startswith("70")):
        return f"0{digits}"
    return digits


# --- 줄 ---


def headers_of(columns: Sequence[Column], headers: Sequence[str]) -> dict[str, int]:
    """열 field → 칸 위치. 필수·key 열의 제목이 없거나 제목이 겹치면 `invalid_file`."""
    known = [h for h in headers if h]
    if len(set(known)) != len(known):
        raise InvalidFile("제목이 겹친다")
    where = {h: i for i, h in enumerate(headers) if h}
    missing = [c.header for c in columns if c.required and c.header not in where]
    if missing:
        raise InvalidFile("필수 열이 없다", fields={h: ["required"] for h in missing})
    return {c.field: where[c.header] for c in columns if c.header in where}


def parse_rows(
    columns: Sequence[Column], key_fields: Sequence[str], sheet: Sheet
) -> list[ParsedRow]:
    """줄마다 값과 칸 오류. key 열이 빠졌거나 비면 `required`, 같은 key 의 뒤 줄은
    `duplicate_in_file`(첫 key 열)."""
    for key in key_fields:
        header = next(c.header for c in columns if c.field == key)
        if header not in sheet.headers:
            raise InvalidFile("key 열이 없다", fields={header: ["required"]})
    where = headers_of(columns, sheet.headers)
    by_field: Mapping[str, Column] = {c.field: c for c in columns}
    seen: set[tuple[object, ...]] = set()
    parsed = []
    for number, cells_ in sheet.rows:
        row = ParsedRow(number, {})
        for name, index in where.items():
            column = by_field[name]
            raw = cells_[index] if index < len(cells_) else Raw(None)
            try:
                value = parse(column, raw)
                if value is None and name in key_fields:
                    raise CellError("required", "key 칸이 비었다")
                row.values[name] = value
            except CellError as error:
                row.errors.append(row_error(number, column, error, raw.value))
        if key_fields and not row.errors:
            ident = tuple(row.values[k] for k in key_fields)
            if ident in seen:
                first = by_field[key_fields[0]]
                row.errors.append(
                    row_error(
                        number,
                        first,
                        CellError("duplicate_in_file", "파일 안에서 겹친다"),
                        row.values[key_fields[0]],
                    )
                )
            seen.add(ident)
        parsed.append(row)
    return parsed


def row_error(number: int, column: Column, error: CellError, value: object) -> RowError:
    shown = "" if value is None else str(value)
    return RowError(number, column.header, error.code, error.message, shown[:200])
