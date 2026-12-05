"""모델 도구 묶음 `ModelToolset`(spec/modules/mcp.md 「모델 도구」).

```python
ModelToolset(
    Booking,
    BOOKINGS,                                   # 목록 정의(core.listing.ListSpec)
    scopes={"read": "booking.read", "write": "booking.update"},
    write_fields=["memo", "starts_at"],         # 기본 빈 목록 → 쓰기 도구 없음
    service=services,                 # create(principal, values)·update(principal, pk, changes)
    confirm=["update"],
    actions=[ModelAction("cancel", "booking.cancel", services.cancel)],
).register()
```

- `list_<복수>`: `q`·`filter`·`sort`·`page_size`(1–50, 기본 20)·`cursor`
  → `{items, total, next_cursor}`. 목록 정의의 허용 목록·필드 공개를 그대로, 쪽 넘김은 keyset.
- `get_<단수>`: `id` → 목록과 같은 필드 공개의 한 행. 없거나 다른 테넌트면 `not_found`.
- `update_<단수>`: `id` + `write_fields` 중 보낸 것만 → `service.update`.
  허용 목록 밖 키는 `invalid_args`.
- `create_<단수>`: `write_fields` → `service.create`. 서비스에 그 함수가 없으면 도구가 없다.
- `actions`: 상태 전이 같은 전용 동작 → `<이름>_<단수>`(`id` + 동작 인자).

FK·기본 키·편집 불가 필드는 `write_fields` 에 둘 수 없다(등록 오류).
상태·금액도 넣지 말고 `actions` 로.
"""

from __future__ import annotations

import datetime as dt
import decimal
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from django.core.exceptions import ImproperlyConfigured, ObjectDoesNotExist
from django.db import models
from pydantic import BaseModel, ConfigDict, Field, create_model

from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.fields import is_secret
from sandcorp_kit.core.listing import MAX_PAGE_SIZE, ListSpec, Row
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import is_scope
from sandcorp_kit.mcp.registry import Tool, ToolContext, register

DEFAULT_PAGE_SIZE = 20
MAX_TOOL_PAGE_SIZE = min(50, MAX_PAGE_SIZE)

type ActionRun = Callable[[Principal, Any, BaseModel | None], models.Model]  # Any: pk


@dataclass(frozen=True)
class ModelAction:
    """전용 동작 하나. `run(principal, pk, args)` 는 업무 서비스 함수(상태 전이 등)."""

    name: str
    scope: str
    run: ActionRun
    args: type[BaseModel] | None = None
    description: str = ""
    confirm: bool = False
    destructive: bool = False


_SIMPLE_TYPES: tuple[tuple[type[models.Field[Any, Any]], type], ...] = (
    (models.BooleanField, bool),
    (models.IntegerField, int),
    (models.FloatField, float),
    (models.DecimalField, decimal.Decimal),
    (models.DateTimeField, dt.datetime),  # DateField 보다 먼저(하위 클래스)
    (models.DateField, dt.date),
    (models.TimeField, dt.time),
    (models.UUIDField, uuid.UUID),
    (models.CharField, str),
    (models.TextField, str),
)


def _annotation(column: models.Field[Any, Any]) -> tuple[Any, dict[str, Any]]:  # Any: 타입 식
    """Django 필드 → (pydantic 타입, Field 인자)."""
    constraints: dict[str, Any] = {}
    if column.choices:
        values = tuple(value for value, _ in column.flatchoices)
        kind: Any = Literal[values]
    else:
        found = next((t for f, t in _SIMPLE_TYPES if isinstance(column, f)), None)
        if found is None:
            raise ImproperlyConfigured(f"MCP 쓰기 필드 형을 모른다: {column!r}")
        kind = found
        if isinstance(column, models.CharField) and column.max_length:
            constraints["max_length"] = column.max_length
    if column.null:
        kind = kind | None
    if column.help_text:
        constraints["description"] = str(column.help_text)
    return kind, constraints


_STRICT = ConfigDict(extra="forbid")


def _model(name: str, fields: Mapping[str, tuple[Any, Any]]) -> type[BaseModel]:  # Any: 타입 식
    return create_model(name, __config__=_STRICT, **fields)  # type: ignore[call-overload,no-any-return]


@dataclass
class ModelToolset:
    model: type[models.Model]
    list_spec: ListSpec
    scopes: Mapping[str, str]
    write_fields: Sequence[str] = ()
    service: object | None = None
    actions: Sequence[ModelAction] = ()
    confirm: Collection[str] = ()  # "create"·"update"
    singular: str = ""
    plural: str = ""
    _built: list[Tool] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.list_spec.model is not self.model:
            raise ImproperlyConfigured("ModelToolset: list_spec 의 모델이 다르다")
        for key in ("read", *(("write",) if self.write_fields else ())):
            if not is_scope(self.scopes.get(key, "")):
                raise ImproperlyConfigured(f"ModelToolset: scopes[{key!r}] 가 구체 스코프가 아니다")
        self.singular = self.singular or self.model._meta.model_name or ""
        self.plural = self.plural or self.singular + "s"
        for name in self.write_fields:
            self._writable(name)

    # 필드 ---------------------------------------------------------------

    def _writable(self, name: str) -> models.Field[Any, Any]:
        try:
            column = self.model._meta.get_field(name)
        except Exception as error:
            raise ImproperlyConfigured(f"ModelToolset: 없는 쓰기 필드 {name!r}") from error
        if (
            not isinstance(column, models.Field)
            or not column.concrete
            or column.primary_key
            or column.is_relation
            or not column.editable
        ):
            raise ImproperlyConfigured(
                f"ModelToolset: 쓸 수 없는 필드 {name!r}(FK·기본 키·편집 불가는 actions 로)"
            )
        if is_secret(self.model, name):
            raise ImproperlyConfigured(
                f"ModelToolset: secret 필드 {name!r} 는 쓰기 필드가 될 수 없다"
            )
        return column

    def _pk_type(self) -> type:
        pk = self.model._meta.pk
        assert pk is not None
        return int if isinstance(pk, models.IntegerField) else str

    # 도구 ---------------------------------------------------------------

    def tools(self) -> list[Tool]:
        if self._built:
            return self._built
        built = [self._list_tool(), self._get_tool()]
        update = getattr(self.service, "update", None)
        create = getattr(self.service, "create", None)
        if self.write_fields and callable(update):
            built.append(self._update_tool(update))
        if self.write_fields and callable(create):
            built.append(self._create_tool(create))
        built += [self._action_tool(action) for action in self.actions]
        self._built = built
        return built

    def register(self) -> list[Tool]:
        return [register(entry) for entry in self.tools()]

    def _row(self, principal: Principal, pk: object) -> Row:
        """목록과 같은 필드 공개로 한 행. 기본 매니저(문맥 테넌트)로 찾는다."""
        shown = self.list_spec.output_fields(principal.scopes)
        row = self.model._default_manager.filter(pk=pk).values(*shown).first()
        if row is None:
            raise NotFound("없다")
        return self.list_spec.present(principal, [dict(row)], shown, target_id=pk)[0]

    def _list_tool(self) -> Tool:
        spec = self.list_spec
        args = _model(
            f"List{self.plural.title()}Args",
            {
                "q": (str, Field("", max_length=200, description="검색어")),
                "filter": (
                    dict[str, str],
                    Field(
                        default_factory=dict,
                        description="필드 → 값(`<필드>__in` 은 쉼표 목록). 허용: "
                        + ", ".join(sorted(spec.filters)),
                    ),
                ),
                "sort": (
                    str,
                    Field(
                        "", description="쉼표 목록, `-` 는 내림차순. 허용: " + ", ".join(spec.sorts)
                    ),
                ),
                "page_size": (int, Field(DEFAULT_PAGE_SIZE, ge=1, le=MAX_TOOL_PAGE_SIZE)),
                "cursor": (str | None, Field(None, description="앞 결과의 next_cursor")),
            },
        )

        def handler(ctx: ToolContext, values: Any) -> object:  # Any: 만든 인자 모델
            params = {f"filter[{k}]": v for k, v in values.filter.items()}
            if values.q:
                params["q"] = values.q
            if values.sort:
                params["sort"] = values.sort
            return spec.run_keyset(
                ctx.principal, params, cursor=values.cursor, limit=values.page_size
            )

        return Tool(
            name=f"list_{self.plural}",
            description=f"{self.model._meta.verbose_name_plural} 목록을 검색한다",
            scope=self.scopes["read"],
            args=args,
            handler=handler,
            read_only=True,
            idempotent=True,
        )

    def _get_tool(self) -> Tool:
        args = _model(f"Get{self.singular.title()}Args", {"id": (self._pk_type(), ...)})

        def handler(ctx: ToolContext, values: Any) -> object:  # Any: 만든 인자 모델
            return self._row(ctx.principal, values.id)

        return Tool(
            name=f"get_{self.singular}",
            description=f"{self.model._meta.verbose_name} 한 건을 본다",
            scope=self.scopes["read"],
            args=args,
            handler=handler,
            read_only=True,
            idempotent=True,
        )

    def _write_args(self, name: str, *, with_id: bool) -> type[BaseModel]:
        fields: dict[str, tuple[Any, Any]] = {}
        if with_id:
            fields["id"] = (self._pk_type(), ...)
        for column_name in self.write_fields:
            column = self._writable(column_name)
            kind, constraints = _annotation(column)
            required = not with_id and not column.has_default() and not column.null
            default = ... if required else (column.get_default() if not with_id else None)
            fields[column_name] = (kind, Field(default, **constraints))
        return _model(name, fields)

    def _update_tool(self, update: Callable[..., models.Model]) -> Tool:
        args = self._write_args(f"Update{self.singular.title()}Args", with_id=True)

        def changes(values: BaseModel) -> dict[str, object]:
            given = values.model_dump(exclude_unset=True)
            given.pop("id", None)
            if not given:
                raise InvalidArgs("바꿀 값이 없다", fields={"arguments": ["required"]})
            return given

        def preview(ctx: ToolContext, values: Any) -> object:  # Any: 만든 인자 모델
            wanted = changes(values)
            current = self.model._default_manager.filter(pk=values.id).values(*wanted).first()
            if current is None:
                raise NotFound("없다")
            shown = values.model_dump(mode="json", exclude_unset=True)
            # 지금 값은 `_row` 와 같은 공개(ListSpec 출력 필드 ∩ 읽기 스코프)로만 낸다 — M0 기본
            # 거부. 바꿀 값(to)은 주체가 보낸 것이다.
            readable = set(self.list_spec.output_fields(ctx.principal.scopes))
            current = self.list_spec.present(
                ctx.principal, [current], [n for n in wanted if n in readable]
            )[0]
            return {
                "id": values.id,
                "changes": {
                    name: (
                        {"from": current[name], "to": shown[name]}
                        if name in readable
                        else {"to": shown[name]}
                    )
                    for name in wanted
                },
            }

        def handler(ctx: ToolContext, values: Any) -> object:  # Any: 만든 인자 모델
            try:
                saved = update(ctx.principal, values.id, changes(values))
            except ObjectDoesNotExist as error:
                raise NotFound("없다") from error
            return self._row(ctx.principal, saved.pk)

        return Tool(
            name=f"update_{self.singular}",
            description=f"{self.model._meta.verbose_name} 의 "
            + ", ".join(self.write_fields)
            + " 을 고친다(보낸 필드만)",
            scope=self.scopes["write"],
            args=args,
            handler=handler,
            idempotent=True,
            confirm="update" in self.confirm,
            preview=preview,
        )

    def _create_tool(self, create: Callable[..., models.Model]) -> Tool:
        args = self._write_args(f"Create{self.singular.title()}Args", with_id=False)

        def handler(ctx: ToolContext, values: Any) -> object:  # Any: 만든 인자 모델
            saved = create(ctx.principal, values.model_dump())
            return self._row(ctx.principal, saved.pk)

        return Tool(
            name=f"create_{self.singular}",
            description=f"{self.model._meta.verbose_name} 를 만든다",
            scope=self.scopes["write"],
            args=args,
            handler=handler,
            confirm="create" in self.confirm,
        )

    def _action_tool(self, action: ModelAction) -> Tool:
        fields: dict[str, tuple[Any, Any]] = {"id": (self._pk_type(), ...)}
        if action.args is not None:
            for name, info in action.args.model_fields.items():
                fields[name] = (info.annotation, info)
        args = _model(f"{action.name.title()}{self.singular.title()}Args", fields)

        def handler(ctx: ToolContext, values: Any) -> object:  # Any: 만든 인자 모델
            extra = None
            if action.args is not None:
                extra = action.args.model_validate(values.model_dump(exclude={"id"}))
            try:
                saved = action.run(ctx.principal, values.id, extra)
            except ObjectDoesNotExist as error:
                raise NotFound("없다") from error
            return self._row(ctx.principal, saved.pk)

        return Tool(
            name=f"{action.name}_{self.singular}",
            description=action.description or f"{self.singular} {action.name}",
            scope=action.scope,
            args=args,
            handler=handler,
            destructive=action.destructive,
            confirm=action.confirm,
        )
