"""목록 규약(spec/modules/core.md 「목록 쿼리」).

```python
BOOKINGS = ListSpec(
    Booking,
    fields=["status", "course__name", "student__name", "student__phone"],
    search=["student__name", "student__phone"],
    filters={"status": ["exact", "in"], "student__phone": ["exact"]},
    sorts=["status", "student__name"],
    group_by=["status"],
)
page = BOOKINGS.run(principal, {"q": "김", "sort": "-status", "page": "1"})
```

경로는 ORM 경로(`student__phone`)이고 정방향 FK·일대일만 거친다.
필드 공개 규칙(`fields.FieldRule`)은 경로의 모든 마디에 적용한다.
읽을 수 없는 필드는 출력에서 빠지고 `q` 검색 대상에서 빠지며,
`filter[…]`·`sort`·`group_by` 에 쓰면 허용 목록 밖 필드와 같은 400 `invalid_filter` 다.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypedDict, final

from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured, ValidationError
from django.db import models
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest, JsonResponse

from sandcorp_kit.core.errors import InvalidFilter
from sandcorp_kit.core.fields import can_read, is_secret
from sandcorp_kit.core.principal import Principal

Lookup = Literal["exact", "in"]
LOOKUPS: frozenset[str] = frozenset({"exact", "in"})
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
# 오류 메시지는 하나다. 없는 필드와 읽을 수 없는 필드를 말로도 구분하지 않는다.
INVALID_QUERY_MESSAGE = "목록 쿼리가 올바르지 않다"

_FILTER_KEY = re.compile(r"^filter\[([a-z0-9_]+)\]$")
_TEXT_FIELDS = (models.CharField, models.TextField)

# JSON 으로 내보낼 행 값. DB 값은 형이 여럿이라 object 로 둔다(JsonResponse 의 인코더가 바꾼다).
Row = dict[str, object]


@final
class ListPage(TypedDict):
    items: list[Row]
    total: int
    page: int
    page_size: int


@final
class Group(TypedDict):
    key: Row
    count: int


@final
class GroupPage(TypedDict):
    groups: list[Group]
    total: int


Segment = tuple[type[models.Model], str]


def _resolve(model: type[models.Model], path: str) -> list[Segment]:
    """경로의 마디(모델, 필드 이름). 정방향 FK·일대일만 거치고 끝은 실제 열이어야 한다."""
    segments: list[Segment] = []
    current = model
    names = path.split("__")
    for index, name in enumerate(names):
        try:
            found = current._meta.get_field(name)
        except FieldDoesNotExist as error:
            raise ImproperlyConfigured(f"{model.__name__}: 없는 경로 {path!r}") from error
        if not isinstance(found, models.Field) or not found.concrete or found.many_to_many:
            raise ImproperlyConfigured(f"{model.__name__}: 열이 아닌 경로 {path!r}")
        segments.append((current, found.name))
        if index < len(names) - 1:
            if not isinstance(found, models.ForeignKey):
                raise ImproperlyConfigured(
                    f"{model.__name__}: FK 가 아닌 곳을 거치는 경로 {path!r}"
                )
            related = found.related_model
            assert isinstance(related, type) and issubclass(related, models.Model)
            current = related
    return segments


def _end_field(model: type[models.Model], path: str) -> "models.Field[object, object]":
    last_model, name = _resolve(model, path)[-1]
    found = last_model._meta.get_field(name)
    assert isinstance(found, models.Field)
    return found


@dataclass(frozen=True)
class ListSpec:
    """목록 정의. 허용 목록 밖은 모두 거부(기본 거부)한다. 출력은 언제나 `id` 를 포함한다."""

    model: type[models.Model]
    fields: Sequence[str]
    search: Sequence[str] = ()
    filters: Mapping[str, Sequence[str]] = field(default_factory=dict)
    sorts: Sequence[str] = ()
    group_by: Sequence[str] = ()
    # `sort` 가 없을 때의 정렬. 끝에 언제나 `id` 가 붙는다.
    default_sort: Sequence[str] = ()

    def __post_init__(self) -> None:
        pk = self.model._meta.pk
        assert pk is not None
        output = [pk.name, *(f for f in self.fields if f != pk.name)]
        object.__setattr__(self, "fields", tuple(output))
        declared = {
            *self.fields,
            *self.search,
            *self.filters,
            *self.sorts,
            *self.group_by,
            *(s.removeprefix("-") for s in self.default_sort),
        }
        for path in declared:
            for seg_model, name in _resolve(self.model, path):
                if is_secret(seg_model, name):
                    raise ImproperlyConfigured(
                        f"{self.model.__name__}: secret 필드는 목록에 둘 수 없다 {path!r}"
                    )
        for path in self.search:
            if not isinstance(_end_field(self.model, path), _TEXT_FIELDS):
                raise ImproperlyConfigured(f"{self.model.__name__}: 글자 필드만 검색한다 {path!r}")
        for path, lookups in self.filters.items():
            unknown = set(lookups) - LOOKUPS
            if unknown or not lookups:
                raise ImproperlyConfigured(f"{self.model.__name__}: 모르는 조회 {path!r} {unknown}")
        for sort in self.default_sort:
            if sort.removeprefix("-") not in self.sorts:
                raise ImproperlyConfigured(f"{self.model.__name__}: sorts 밖 기본 정렬 {sort!r}")

    # 필드 권한 --------------------------------------------------------------

    def readable(self, path: str, scopes: Iterable[str]) -> bool:
        """경로의 모든 마디를 읽을 수 있나."""
        granted = frozenset(scopes)
        return all(can_read(m, n, granted) for m, n in _resolve(self.model, path))

    def output_fields(self, scopes: Iterable[str]) -> list[str]:
        granted = frozenset(scopes)
        return [f for f in self.fields if self.readable(f, granted)]

    # 실행 -------------------------------------------------------------------

    def run(
        self,
        principal: Principal,
        params: Mapping[str, str],
        queryset: QuerySet[models.Model] | None = None,
    ) -> ListPage | GroupPage:
        """쿼리 값을 검사하고 목록 또는 집계를 낸다. 틀리면 `InvalidFilter`(모은 `fields`)."""
        scopes = principal.scopes
        errors: dict[str, list[str]] = {}

        def reject(param: str) -> None:
            errors[param] = ["invalid_filter"]

        conditions = Q()
        sort_keys: list[str] = []
        group_keys: list[str] = []
        page, page_size = 1, DEFAULT_PAGE_SIZE
        search = ""

        for param, value in params.items():
            if param == "q":
                search = value.strip()
            elif param == "page":
                page = _positive_int(value) or 0
                if not page:
                    reject(param)
            elif param == "page_size":
                page_size = _positive_int(value) or 0
                if not 0 < page_size <= MAX_PAGE_SIZE:
                    reject(param)
            elif param == "sort":
                sort_keys = [s.strip() for s in value.split(",")]
                if not all(self._may_sort(s, scopes) for s in sort_keys):
                    reject(param)
            elif param == "group_by":
                group_keys = [g.strip() for g in value.split(",")]
                if not all(
                    g in self.group_by and self.readable(g, scopes) for g in group_keys
                ) or len(set(group_keys)) != len(group_keys):
                    reject(param)
            elif match := _FILTER_KEY.match(param):
                condition = self._filter(match.group(1), value, scopes)
                if condition is None:
                    reject(param)
                else:
                    conditions &= condition
            else:
                reject(param)
        if group_keys and "sort" in params:
            reject("sort")
        if errors:
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields=errors)

        qs: QuerySet[models.Model] = (
            self.model._default_manager.all() if queryset is None else queryset
        )
        qs = qs.filter(conditions)
        if search:
            qs = self._search(qs, search, scopes)
        if group_keys:
            return self._groups(qs, group_keys)
        return self._page(qs, sort_keys or list(self.default_sort), page, page_size, scopes)

    def _may_sort(self, key: str, scopes: frozenset[str]) -> bool:
        path = key.removeprefix("-")
        return path in self.sorts and self.readable(path, scopes)

    def _filter(self, key: str, raw: str, scopes: frozenset[str]) -> Q | None:
        """`filter[<key>]` 하나의 조건. 허용 밖·읽을 수 없음·값 오류는 모두 `None`."""
        path, lookup = key, "exact"
        if key.endswith("__in"):
            path, lookup = key.removesuffix("__in"), "in"
        if lookup not in self.filters.get(path, ()) or not self.readable(path, scopes):
            return None
        target = _end_field(self.model, path)
        try:
            if lookup == "in":
                values = [target.to_python(v) for v in raw.split(",")]
                return Q(**{f"{path}__in": values})
            return Q(**{path: target.to_python(raw)})
        except ValidationError:
            return None

    def _search(
        self, qs: QuerySet[models.Model], term: str, scopes: frozenset[str]
    ) -> QuerySet[models.Model]:
        """읽을 수 있는 검색 필드만 본다. 하나도 없으면 맞는 행이 없다."""
        paths = [p for p in self.search if self.readable(p, scopes)]
        if not paths:
            return qs.none()
        condition = Q()
        for path in paths:
            condition |= Q(**{f"{path}__icontains": term})
        return qs.filter(condition)

    def _page(
        self,
        qs: QuerySet[models.Model],
        sort_keys: list[str],
        page: int,
        page_size: int,
        scopes: frozenset[str],
    ) -> ListPage:
        pk = self.model._meta.pk
        assert pk is not None
        if not any(s.removeprefix("-") == pk.name for s in sort_keys):
            sort_keys = [*sort_keys, pk.name]
        total = qs.count()
        start = (page - 1) * page_size
        rows = qs.order_by(*sort_keys).values(*self.output_fields(scopes))[
            start : start + page_size
        ]
        return {
            "items": [dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def _groups(self, qs: QuerySet[models.Model], keys: list[str]) -> GroupPage:
        counted = qs.order_by().values(*keys).annotate(_kit_count=Count("pk")).order_by(*keys)
        groups: list[Group] = []
        total = 0
        for row in counted:
            count = int(row.pop("_kit_count"))
            groups.append({"key": dict(row), "count": count})
            total += count
        return {"groups": groups, "total": total}


def _positive_int(value: str) -> int | None:
    return int(value) if value.isdecimal() and int(value) > 0 else None


def query_params(request: HttpRequest) -> dict[str, str]:
    """`request.GET` 을 한 값씩으로. 같은 키가 둘 이상이면 `invalid_filter`."""
    repeated = {k: ["invalid_filter"] for k in request.GET if len(request.GET.getlist(k)) > 1}
    if repeated:
        raise InvalidFilter(INVALID_QUERY_MESSAGE, fields=repeated)
    return {k: request.GET[k] for k in request.GET}


def list_response(
    spec: ListSpec,
    request: HttpRequest,
    principal: Principal,
    queryset: QuerySet[models.Model] | None = None,
) -> JsonResponse:
    """HTTP 목록 응답. 오류는 `InvalidFilter` 로 올라가 미들웨어가 오류 형식으로 바꾼다."""
    result = spec.run(principal, query_params(request), queryset)
    return JsonResponse(result, json_dumps_params={"ensure_ascii": False})
