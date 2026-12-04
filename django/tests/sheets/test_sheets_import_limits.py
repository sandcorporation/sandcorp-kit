"""가져오기 자원 제한 — 파싱 전 거부(spec/modules/sheets.md 「자원 제한」)."""

# ruff: noqa: E501 — 손으로 짠 xlsx 부품(XML 한 줄)

import io
import os
import zipfile

import pytest
from openpyxl import Workbook

from sandcorp_kit.sheets import reader
from sandcorp_kit.sheets.reader import FileTooLarge, InvalidFile, TooManyRows

_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    "</Types>"
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>"
)
_BOOK = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<sheets><sheet name="s" sheetId="1" r:id="rId1"/></sheets></workbook>'
)
_BOOK_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    "</Relationships>"
)


def _xlsx(rows: int, *, dimension: bool = True) -> bytes:
    """제목 줄 + `rows` 줄짜리 xlsx 를 손으로 짠다(openpyxl 로 쓰면 5만 줄이 느리다)."""
    body = "".join(
        f'<row r="{n}"><c r="A{n}" t="inlineStr"><is><t>x{n}</t></is></c></row>'
        for n in range(1, rows + 2)
    )
    dim = f'<dimension ref="A1:A{rows + 1}"/>' if dimension else ""
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{dim}<sheetData>{body}</sheetData></worksheet>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _TYPES)
        archive.writestr("_rels/.rels", _RELS)
        archive.writestr("xl/workbook.xml", _BOOK)
        archive.writestr("xl/_rels/workbook.xml.rels", _BOOK_RELS)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return out.getvalue()


def test_handmade_file_reads() -> None:
    sheet = reader.read(_xlsx(3), max_rows=10, max_columns=5)
    assert sheet.headers == ["x1"]
    assert [n for n, _ in sheet.rows] == [2, 3, 4]


def test_eleven_megabytes_rejected_before_opening() -> None:
    with pytest.raises(FileTooLarge):
        reader.read(os.urandom(11 * 1024 * 1024), max_rows=10, max_columns=5)


def test_zip_bomb_entries_rejected() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for n in range(10_001):
            archive.writestr(f"e/{n}", b"")
    with pytest.raises(FileTooLarge):
        reader.read(out.getvalue(), max_rows=10, max_columns=5)


def test_zip_bomb_size_rejected() -> None:
    """압축은 작지만 풀면 100MB 를 넘는다 → 풀기 전에 거부."""
    out = io.BytesIO()
    chunk = b"\0" * (1024 * 1024)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        info = zipfile.ZipInfo("xl/worksheets/sheet1.xml")
        info.compress_type = zipfile.ZIP_DEFLATED
        with archive.open(info, "w", force_zip64=True) as entry:
            for _ in range(101):
                entry.write(chunk)
    assert len(out.getvalue()) < 1024 * 1024
    with pytest.raises(FileTooLarge):
        reader.read(out.getvalue(), max_rows=10, max_columns=5)


def test_fifty_thousand_and_one_rows_rejected_by_dimension() -> None:
    with pytest.raises(TooManyRows):
        reader.read(_xlsx(50_001), max_rows=50_000, max_columns=100)


def test_lying_dimension_still_stops_at_limit() -> None:
    """선언된 크기가 없어도 세며 끊는다."""
    with pytest.raises(TooManyRows):
        reader.read(_xlsx(11, dimension=False), max_rows=10, max_columns=5)
    assert len(reader.read(_xlsx(10, dimension=False), max_rows=10, max_columns=5).rows) == 10


def test_too_many_columns_rejected() -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append([f"c{n}" for n in range(6)])
    out = io.BytesIO()
    book.save(out)
    with pytest.raises(TooManyRows):
        reader.read(out.getvalue(), max_rows=10, max_columns=5)


def test_two_sheets_and_garbage_are_invalid() -> None:
    book = Workbook()
    book.create_sheet("둘")
    out = io.BytesIO()
    book.save(out)
    with pytest.raises(InvalidFile):
        reader.read(out.getvalue(), max_rows=10, max_columns=5)
    with pytest.raises(InvalidFile):
        reader.read(b"not a zip", max_rows=10, max_columns=5)
