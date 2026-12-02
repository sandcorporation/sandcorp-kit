"""`SheetSpec` — 열 정의 하나로 내보내기·양식·가져오기(spec/modules/sheets.md 「SheetSpec」)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Literal

from django.core.exceptions import ImproperlyConfigured
from django.db import models

from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.core.principal import Principal

ColumnType = Literal[
    "text", "int", "decimal", "date", "datetime", "bool", "choice", "phone", "email", "money"
]
TYPES: frozenset[str] = frozenset(ColumnType.__args__)  # type: ignore[attr-defined]
Mode = Literal["create", "upsert"]
# 줄 저장 = 업무 서비스 함수. (주체(via=import), 열 field → 값, 기존 행 또는 None).
# 값에는 파일에 있는 열만 담긴다. 모델을 직접 저장하는 기본값은 두지 않는다.
SaveRow = Callable[[Principal, Mapping[str, object], models.Model | None], object]
ROW_CODES = frozenset(
    {"required", "invalid_type", "invalid_choice", "duplicate_in_file", "not_found", "exists"}
    | {"forbidden", "invalid_phone", "masked_value"}
)


class CellError(Rejected):
    """칸 하나의 가져오기 오류. `parse` 훅·`save_row` 가 올리면 그 줄의 오류가 된다.

    갈래 `Rejected`(경계 `sheets-row`) — code 는 `ROW_CODES` 중 하나다(계약표 「동적 code」).
    """

    def __init__(self, code: str, message: str = "") -> None:
        if code not in ROW_CODES:
            raise ValueError(f"모르는 줄 오류 코드: {code!r}")
        super().__init__(message or code, code=code)
        self.message = message or code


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
    # 가져오기: 타입 규칙으로 읽은 값 → 저장값(참조 찾기 등). 못 찾으면 `CellError("not_found")`.
    parse: Callable[[object], object] | None = None


@dataclass(frozen=True, slots=True)
class SheetSpec:
    """시트 정의. 내보내기는 `list_spec` 의 필터·검색·정렬·필드 공개를 그대로 쓴다."""

    key: str
    list_spec: ListSpec
    columns: Sequence[Column]
    title: str = ""
    max_columns: int = 100
    # 가져오기(K17). `save_row` 가 없으면 가져올 수 없는 시트다.
    key_fields: tuple[str, ...] = ()
    mode: Mode = "create"
    save_row: SaveRow | None = None
    # 미리보기에서 줄마다 `check(주체, write_scope, 기존 행)` — 거부면 `forbidden`.
    write_scope: str = ""
    max_rows: int = 50_000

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
        fields = {c.field for c in self.columns}
        if not set(self.key_fields) <= fields or any("__" in k for k in self.key_fields):
            raise ImproperlyConfigured(f"{name}: key_fields 는 열의 모델 필드(경로 아님)")
        if self.mode not in ("create", "upsert") or (self.mode == "upsert" and not self.key_fields):
            raise ImproperlyConfigured(f"{name}: upsert 는 key_fields 가 필요하다")

    @property
    def model(self) -> type[models.Model]:
        return self.list_spec.model

    def column(self, field: str) -> Column:
        return next(c for c in self.columns if c.field == field)

    def visible_columns(self, scopes: Iterable[str]) -> list[Column]:
        """읽을 수 있는 열만(필드 공개 — 경로의 모든 마디)."""
        granted = frozenset(scopes)
        return [c for c in self.columns if self.list_spec.readable(c.field, granted)]


def _validate(key: str, spec: SheetSpec) -> None:
    """가져오기 필수 검증 — `save_row`, upsert 의 조건 없는 `UniqueConstraint(tenant, *key_fields)`
    (동시 가져오기 경합을 DB 가 막는다). 열 검사는 `SheetSpec.__post_init__`."""
    name = f"SheetSpec {spec.key!r}"
    if key != spec.key:
        raise ImproperlyConfigured(f"{name}: 등록 키 {key!r} 와 다르다")
    if spec.save_row is None:
        raise ImproperlyConfigured(f"{name}: 가져오기는 save_row(업무 서비스 함수)가 필요하다")
    if spec.mode == "upsert":
        wanted = {"tenant", *spec.key_fields}
        if not any(
            isinstance(c, models.UniqueConstraint)
            and c.condition is None
            and set(c.fields) == wanted
            for c in spec.model._meta.constraints
        ):
            raise ImproperlyConfigured(f"{name}: upsert 는 UniqueConstraint{sorted(wanted)} 필요")


# 시트 키 → 시트. 같은 키·같은 모델이면 새 정의 반영(모듈 재적재), 모델이 다르면 겹침.
SHEETS: Registry[str, SheetSpec] = Registry(
    "sheets.sheets",
    identity=lambda spec: (spec.key, spec.model._meta.label),
    validate=_validate,
)


def register(spec: SheetSpec) -> SheetSpec:
    """가져오기 시트를 등록한다(앱의 `sheets.py` 에서 — `kit_sheets` 가 자동으로 읽는다)."""
    return SHEETS.register(spec.key, spec)


def registered(key: str) -> SheetSpec | None:
    return SHEETS.get(key)
