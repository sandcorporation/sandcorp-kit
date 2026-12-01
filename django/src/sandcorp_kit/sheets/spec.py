"""`SheetSpec` — 열 정의 하나로 내보내기·양식(spec/modules/sheets.md 「SheetSpec」)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Literal

from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.listing import ListSpec

ColumnType = Literal[
    "text", "int", "decimal", "date", "datetime", "bool", "choice", "phone", "email", "money"
]
TYPES: frozenset[str] = frozenset(ColumnType.__args__)  # type: ignore[attr-defined]


@dataclass(frozen=True, slots=True)
class Column:
    """열 하나. `field` 는 목록 정의(`ListSpec.fields`)의 경로여야 한다.

    `choices` 는 저장값 → 표시값. `format` 은 저장값 → 칸 값(기본 규칙 대신).
    """

    header: str
    field: str
    type: ColumnType = "text"
    required: bool = False
    choices: Mapping[str, str] = dataclass_field(default_factory=dict)
    example: str = ""
    format: Callable[[object], object] | None = None


@dataclass(frozen=True, slots=True)
class SheetSpec:
    """시트 정의. 내보내기는 `list_spec` 의 필터·검색·정렬·필드 공개를 그대로 쓴다."""

    key: str
    list_spec: ListSpec
    columns: Sequence[Column]
    title: str = ""
    max_columns: int = 100

    def __post_init__(self) -> None:
        name = f"SheetSpec {self.key!r}"
        if not self.columns or len(self.columns) > self.max_columns:
            raise ImproperlyConfigured(f"{name}: 열은 1~{self.max_columns}개")
        headers = [c.header for c in self.columns]
        if len(set(headers)) != len(headers):
            raise ImproperlyConfigured(f"{name}: 제목이 겹친다")
        for column in self.columns:
            if column.field not in self.list_spec.fields:
                raise ImproperlyConfigured(f"{name}: 목록 정의 밖 필드 {column.field!r}")
            if column.type not in TYPES:
                raise ImproperlyConfigured(f"{name}: 모르는 열 타입 {column.type!r}")
            if (column.type == "choice") != bool(column.choices):
                raise ImproperlyConfigured(f"{name}: choice 열만 choices 를 둔다 {column.header}")

    def visible_columns(self, scopes: Iterable[str]) -> list[Column]:
        """읽을 수 있는 열만(필드 공개 — 경로의 모든 마디)."""
        granted = frozenset(scopes)
        return [c for c in self.columns if self.list_spec.readable(c.field, granted)]
