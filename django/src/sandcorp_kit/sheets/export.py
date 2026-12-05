"""내보내기·양식(spec/modules/sheets.md 「내보내기」·「양식」).

목록 규약의 쿼리(`q`·`filter[…]`·`sort`) 그대로 → xlsx(openpyxl write-only, 임시 파일로 흘려
보냄) 또는 CSV(UTF-8 BOM·CP949, 줄 단위 스트리밍). 열은 필드 공개로 거른다.
"""

from __future__ import annotations

import csv
import io
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from typing import IO, Literal

from django.db import models
from django.db.models import QuerySet
from django.http import FileResponse, HttpRequest, StreamingHttpResponse
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.worksheet._write_only import WriteOnlyWorksheet
from openpyxl.worksheet.datavalidation import DataValidation

from sandcorp_kit.core.encfields import shown
from sandcorp_kit.core.errors import FeatureUnavailable, InvalidFilter
from sandcorp_kit.core.fields import PiiPolicy, pii_policy
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE, query_params
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.sheets import cells
from sandcorp_kit.sheets.spec import Column, SheetSpec

# 이보다 많으면 jobs 작업 + storage 서명 주소로 돌린다(storage 가 아직 없으므로 501).
EXPORT_MAX_ROWS = 100_000
CHUNK = 2_000
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
Format = Literal["xlsx", "csv"]
ENCODINGS = {"utf-8": "utf-8-sig", "cp949": "cp949"}


def _cell(sheet: WriteOnlyWorksheet, column: Column | None, stored: object) -> Cell:
    """칸 하나. 글자는 언제나 문자열 칸 — `=…` 이어도 수식이 되지 않는다."""
    shown = cells.value(cells.PLAIN, stored) if column is None else cells.value(column, stored)
    if isinstance(shown, str):
        cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", shown))
        cell.data_type = "s"
        return cell
    cell = WriteOnlyCell(sheet, value=shown)  # type: ignore[arg-type]  # Decimal·date 도 받는다
    if column is not None and column.type in cells.NUMBER_FORMATS:
        cell.number_format = cells.NUMBER_FORMATS[column.type]
    return cell


def _rows(
    queryset: QuerySet[models.Model], columns: Sequence[Column]
) -> Iterator[tuple[object, ...]]:
    rows = queryset.values_list(*[c.field for c in columns]).iterator(chunk_size=CHUNK)
    # 풀 수 없는 봉인 값은 원문 열람(`reveal`)이어도 표지로 — 파일에 암호문·빈칸이 나가지 않는다.
    return (tuple(shown(v) for v in row) for row in rows)


def _masked(
    rows: Iterator[tuple[object, ...]],
    columns: Sequence[Column],
    kinds: Mapping[str, str],
    policy: PiiPolicy,
) -> Iterator[tuple[object, ...]]:
    """개인정보 열의 값을 종류 규칙으로 마스킹해 흘린다(원문 열람 `reveal=1` 이 아닐 때)."""
    kind_by_index = {i: kinds[c.field] for i, c in enumerate(columns) if c.field in kinds}
    if not kind_by_index:
        yield from rows
        return
    for row in rows:
        yield tuple(
            policy.mask(kind_by_index[i], v) if i in kind_by_index else v for i, v in enumerate(row)
        )


def _query(
    spec: SheetSpec,
    principal: Principal,
    params: Mapping[str, str],
    queryset: QuerySet[models.Model] | None,
) -> tuple[list[Column], QuerySet[models.Model]]:
    columns = spec.visible_columns(principal.scopes)
    qs = spec.list_spec.export_query(principal, params, queryset)
    if qs.count() > EXPORT_MAX_ROWS:
        raise FeatureUnavailable(
            "storage", f"{EXPORT_MAX_ROWS:,}줄 넘는 내보내기는 jobs·storage 가 필요하다"
        )
    return columns, qs


def write_xlsx(
    spec: SheetSpec, columns: Sequence[Column], rows: Iterator[tuple[object, ...]], out: IO[bytes]
) -> None:
    book = Workbook(write_only=True)
    sheet = book.create_sheet((spec.title or spec.key)[:31])
    sheet.append([_cell(sheet, None, c.header) for c in columns])
    for row in rows:
        sheet.append([_cell(sheet, c, v) for c, v in zip(columns, row, strict=True)])
    book.save(out)


def csv_lines(
    columns: Sequence[Column], rows: Iterator[tuple[object, ...]], encoding: str
) -> Iterator[bytes]:
    """한 줄씩 인코딩해 흘린다. CP949 로 못 쓰는 글자는 `?`."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    if encoding == "utf-8-sig":
        yield "﻿".encode()
        encoding = "utf-8"
    writer.writerow([cells.guard_csv(c.header) for c in columns])
    for row in rows:
        writer.writerow([cells.csv_text(c, v) for c, v in zip(columns, row, strict=True)])
        yield buffer.getvalue().encode(encoding, errors="replace")
        buffer.seek(0)
        buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue().encode(encoding, errors="replace")


def export_response(
    spec: SheetSpec,
    request: HttpRequest,
    principal: Principal,
    queryset: QuerySet[models.Model] | None = None,
) -> FileResponse | StreamingHttpResponse:
    """`?format=xlsx|csv`(기본 xlsx), CSV 는 `&encoding=utf-8|cp949`(기본 utf-8 BOM).

    나머지 쿼리는 목록 규약 그대로(`page`·`group_by` 는 `invalid_filter`).
    """
    params = query_params(request)
    fmt = params.pop("format", "xlsx")
    encoding = ENCODINGS.get(params.pop("encoding", "utf-8"))
    if fmt not in ("xlsx", "csv") or encoding is None:
        raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"format": ["invalid_filter"]})
    reveal = params.pop("reveal", "") in ("1", "true")
    reason = params.pop("reason", "")
    columns, qs = _query(spec, principal, params, queryset)
    rows = _rows(qs, columns)
    policy = pii_policy()
    kinds = spec.list_spec.pii_paths(c.field for c in columns) if policy is not None else {}
    if policy is not None and kinds:
        # 나가기 전에 — 사유·권한이 모자라면 여기서 막힌다(아무 것도 나가지 않는다).
        policy.on_export(
            principal,
            spec.model,
            count=qs.count(),
            fields=list(kinds),
            reveal=reveal,
            reason=reason,
            action="export",
        )
        if not reveal:
            rows = _masked(rows, columns, kinds, policy)
    if fmt == "csv":
        response = StreamingHttpResponse(
            csv_lines(columns, rows, encoding),
            content_type=f"text/csv; charset={encoding.removesuffix('-sig')}",
        )
        response["Content-Disposition"] = f'attachment; filename="{spec.key}.csv"'
        return response
    out = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)  # noqa: SIM115 — 응답이 닫는다
    write_xlsx(spec, columns, rows, out)
    out.seek(0)
    return FileResponse(out, as_attachment=True, filename=f"{spec.key}.xlsx", content_type=XLSX)


def template_response(spec: SheetSpec) -> FileResponse:
    """양식: 제목 줄 + 예시 줄 + choice·bool 열의 드롭다운(데이터 유효성)."""
    book = Workbook(write_only=True)
    sheet = book.create_sheet((spec.title or spec.key)[:31])
    for index, column in enumerate(spec.columns, start=1):
        options = list(column.choices.values()) if column.type == "choice" else []
        if column.type == "bool":
            options = [cells.TRUE_TEXT, cells.FALSE_TEXT]
        if options:
            rule = DataValidation(type="list", formula1=f'"{",".join(options)}"', allow_blank=True)
            letter = _letter(index)
            rule.add(f"{letter}2:{letter}1048576")
            sheet.data_validations.append(rule)
    sheet.append([_cell(sheet, None, c.header) for c in spec.columns])
    sheet.append([_cell(sheet, None, c.example) for c in spec.columns])
    out = io.BytesIO()
    book.save(out)
    out.seek(0)
    return FileResponse(
        out, as_attachment=True, filename=f"{spec.key}-template.xlsx", content_type=XLSX
    )


def _letter(index: int) -> str:
    from openpyxl.utils import get_column_letter

    return get_column_letter(index)
