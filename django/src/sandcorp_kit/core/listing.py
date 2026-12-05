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

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypedDict, final

from django.core import signing
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models import Count, F, Q, QuerySet
from django.db.models.expressions import OrderBy
from django.http import HttpRequest, JsonResponse
from django.utils import timezone

from sandcorp_kit.core.encfields import (
    EncryptedField,
    Unreadable,
    blind_field,
    blind_q,
    report_unreadable,
)
from sandcorp_kit.core.encfields import shown as shown_value
from sandcorp_kit.core.errors import InvalidCursor, InvalidFilter
from sandcorp_kit.core.fields import call_on_read, can_read, is_secret, pii_kind, pii_policy
from sandcorp_kit.core.principal import Principal

Lookup = Literal["exact", "in", "gte", "lte"]
LOOKUPS: frozenset[str] = frozenset({"exact", "in", "gte", "lte"})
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
class CursorPage(TypedDict):
    items: list[Row]
    total: int
    next_cursor: str | None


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


def _is_sealed(target: "models.Field[object, object]") -> bool:
    return isinstance(target, EncryptedField)


def _sealed_match(target: "models.Field[object, object]", path: str, value: str) -> Q | None:
    """봉인한 열의 정확히 일치 조건 — 짝 블라인드 인덱스가 없으면 `None`(조회 불가)."""
    if blind_field(target.model, target.name) is None:
        return None
    head, _, _ = path.rpartition("__")
    return blind_q(target.model, target.name, value, f"{head}__" if head else "")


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
        self._check_sealed()

    def _check_sealed(self) -> None:
        """봉인한 열은 순서·부분 일치가 없다 — 정확히 일치(짝 블라인드 인덱스)만."""
        name = self.model.__name__
        for path in (*self.sorts, *(s.removeprefix("-") for s in self.default_sort)):
            if _is_sealed(_end_field(self.model, path)):
                raise ImproperlyConfigured(f"{name}: 봉인한 열은 정렬할 수 없다 {path!r}")
        for path, lookups in self.filters.items():
            end = _end_field(self.model, path)
            if not _is_sealed(end):
                continue
            if set(lookups) != {"exact"} or blind_field(end.model, end.name) is None:
                raise ImproperlyConfigured(
                    f"{name}: 봉인한 열은 블라인드 인덱스 짝이 있을 때 exact 만 걸 수 있다 {path!r}"
                )
        for path in self.group_by:
            if _is_sealed(_end_field(self.model, path)):
                raise ImproperlyConfigured(f"{name}: 봉인한 열은 묶을 수 없다 {path!r}")

    # 필드 권한 --------------------------------------------------------------

    def readable(self, path: str, scopes: Iterable[str]) -> bool:
        """경로의 모든 마디를 읽을 수 있나."""
        granted = frozenset(scopes)
        return all(can_read(m, n, granted) for m, n in _resolve(self.model, path))

    def output_fields(self, scopes: Iterable[str]) -> list[str]:
        granted = frozenset(scopes)
        return [f for f in self.fields if self.readable(f, granted)]

    def _default_sorts(self, scopes: Iterable[str]) -> list[str]:
        """`default_sort` 중 읽을 수 있는 것만 — 순서로 비공개 값의 대소가 새지 않게."""
        granted = frozenset(scopes)
        return [s for s in self.default_sort if self.readable(s.removeprefix("-"), granted)]

    # 실행 -------------------------------------------------------------------

    def run(
        self,
        principal: Principal,
        params: Mapping[str, str],
        queryset: QuerySet[models.Model] | None = None,
    ) -> ListPage | GroupPage:
        """쿼리 값을 검사하고 목록 또는 집계를 낸다. 틀리면 `InvalidFilter`(모은 `fields`)."""
        query = self._parse(principal, params, paging=True)
        qs = self._filtered(principal, query, queryset)
        if query.group_keys:
            return self._groups(qs, query.group_keys, principal)
        return self._page(
            qs,
            query.sort_keys or self._default_sorts(principal.scopes),
            query.page,
            query.page_size,
            principal,
        )

    def run_keyset(
        self,
        principal: Principal,
        params: Mapping[str, str],
        *,
        cursor: str | None,
        limit: int,
        queryset: QuerySet[models.Model] | None = None,
    ) -> CursorPage:
        """keyset 쪽 넘김(MCP). `params` 는 `q`·`filter[…]`·`sort` 만.

        `cursor` 는 앞 쪽의 `next_cursor` — 서명한 (쿼리 지문, 마지막 행의 정렬 키 값).
        위조했거나 다른 쿼리의 cursor 는 `InvalidCursor`.
        정렬 키는 `sort`(읽을 수 있는 것만 허용) 또는 `default_sort` 중 읽을 수 있는 것, 끝에 `id`.
        """
        if not 0 < limit <= MAX_PAGE_SIZE:
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"limit": ["invalid_filter"]})
        query = self._parse(principal, params, paging=False)
        scopes = principal.scopes
        sorts = query.sort_keys or self._default_sorts(scopes)
        keys = self._keyset_keys(sorts)
        if self.pii_paths(path for path, _, _ in keys):
            # cursor 는 서명만 하고 암호화하지 않는다 — 개인정보 정렬 키 원문이 들어가면 샌다.
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields={"sort": ["invalid_filter"]})
        fingerprint = _fingerprint(params)
        qs = self._filtered(principal, query, queryset)
        total = qs.count()
        if cursor is not None:
            qs = qs.filter(_after(keys, self._cursor_values(cursor, fingerprint, keys)))
        order = [_order(path, desc) for path, desc, _ in keys]
        paths = [path for path, _, _ in keys]
        shown = self.output_fields(scopes)
        rows = list(qs.order_by(*order).values(*dict.fromkeys([*shown, *paths]))[: limit + 1])
        more = len(rows) > limit
        rows = rows[:limit]
        shown_rows = self.present(principal, [{k: row[k] for k in shown} for row in rows], shown)
        next_cursor = None
        if more:
            last = rows[-1]
            next_cursor = signing.dumps(
                {"q": fingerprint, "v": [last[p] for p in paths]},
                salt=_CURSOR_SALT,
                serializer=_CursorSerializer,
            )
        return {"items": shown_rows, "total": total, "next_cursor": next_cursor}

    def export_query(
        self,
        principal: Principal,
        params: Mapping[str, str],
        queryset: QuerySet[models.Model] | None = None,
    ) -> QuerySet[models.Model]:
        """내보내기(spec/modules/sheets.md): 쪽·집계 없이 `q`·`filter[…]`·`sort` 만 — 목록과 같은
        검사·필드 권한. 정렬은 `sort` 또는 읽을 수 있는 `default_sort`, 끝에 `id`."""
        query = self._parse(principal, params, paging=False)
        sorts = query.sort_keys or [
            s for s in self.default_sort if self.readable(s.removeprefix("-"), principal.scopes)
        ]
        order = [_order(path, desc) for path, desc, _ in self._keyset_keys(sorts)]
        return self._filtered(principal, query, queryset).order_by(*order)

    def _parse(self, principal: Principal, params: Mapping[str, str], *, paging: bool) -> "_Query":
        scopes = principal.scopes
        errors: dict[str, list[str]] = {}

        def reject(param: str) -> None:
            errors[param] = ["invalid_filter"]

        query = _Query()
        for param, value in params.items():
            if param == "q":
                query.search = value.strip()
            elif param == "page" and paging:
                query.page = _positive_int(value) or 0
                if not query.page:
                    reject(param)
            elif param == "page_size" and paging:
                query.page_size = _positive_int(value) or 0
                if not 0 < query.page_size <= MAX_PAGE_SIZE:
                    reject(param)
            elif param == "sort":
                query.sort_keys = [s.strip() for s in value.split(",")]
                if not all(self._may_sort(s, scopes) for s in query.sort_keys):
                    reject(param)
            elif param == "group_by" and paging:
                query.group_keys = [g.strip() for g in value.split(",")]
                if not all(
                    g in self.group_by and self.readable(g, scopes) for g in query.group_keys
                ) or len(set(query.group_keys)) != len(query.group_keys):
                    reject(param)
            elif match := _FILTER_KEY.match(param):
                condition = self._filter(match.group(1), value, scopes)
                if condition is None:
                    reject(param)
                else:
                    query.conditions &= condition
            else:
                reject(param)
        if query.group_keys and "sort" in params:
            reject("sort")
        if errors:
            raise InvalidFilter(INVALID_QUERY_MESSAGE, fields=errors)
        return query

    def _filtered(
        self,
        principal: Principal,
        query: "_Query",
        queryset: QuerySet[models.Model] | None,
    ) -> QuerySet[models.Model]:
        qs: QuerySet[models.Model] = (
            self.model._default_manager.all() if queryset is None else queryset
        )
        qs = qs.filter(query.conditions)
        if query.search:
            qs = self._search(qs, query.search, principal.scopes)
        return qs

    def _keyset_keys(self, sorts: Sequence[str]) -> list[tuple[str, bool, bool]]:
        """(경로, 내림차순, NULL 가능). 끝에 pk 오름차순."""
        pk = self.model._meta.pk
        assert pk is not None
        keys: list[tuple[str, bool, bool]] = []
        for sort in sorts:
            path = sort.removeprefix("-")
            nullable = any(m._meta.get_field(n).null for m, n in _resolve(self.model, path))
            keys.append((path, sort.startswith("-"), nullable))
        if not any(path == pk.name for path, _, _ in keys):
            keys.append((pk.name, False, False))
        return keys

    def _cursor_values(
        self, cursor: str, fingerprint: str, keys: Sequence[tuple[str, bool, bool]]
    ) -> list[object]:
        try:
            data = signing.loads(cursor, salt=_CURSOR_SALT, serializer=_CursorSerializer)
        except signing.BadSignature as error:
            raise InvalidCursor("cursor 가 올바르지 않다") from error
        if not isinstance(data, dict):
            raise InvalidCursor("cursor 가 올바르지 않다")
        values = data.get("v")
        if data.get("q") != fingerprint or not isinstance(values, list) or len(values) != len(keys):
            raise InvalidCursor("cursor 가 이 목록 쿼리의 것이 아니다")
        try:
            return [
                None if raw is None else _end_field(self.model, path).to_python(raw)
                for (path, _, _), raw in zip(keys, values, strict=True)
            ]
        except ValidationError as error:
            raise InvalidCursor("cursor 가 올바르지 않다") from error

    def _may_sort(self, key: str, scopes: frozenset[str]) -> bool:
        path = key.removeprefix("-")
        if path not in self.sorts or not self.readable(path, scopes):
            return False
        return not _is_sealed(_end_field(self.model, path))  # 봉인한 값은 순서가 없다

    def _filter(self, key: str, raw: str, scopes: frozenset[str]) -> Q | None:
        """`filter[<key>]` 하나의 조건. 허용 밖·읽을 수 없음·값 오류는 모두 `None`."""
        path, lookup = key, "exact"
        for suffix in ("in", "gte", "lte"):
            if key.endswith(f"__{suffix}"):
                path, lookup = key.removesuffix(f"__{suffix}"), suffix
                break
        if lookup not in self.filters.get(path, ()) or not self.readable(path, scopes):
            return None
        target = _end_field(self.model, path)
        if _is_sealed(target):  # 봉인한 열은 짝 블라인드 인덱스로 정확히 일치만
            return _sealed_match(target, path, raw) if lookup == "exact" else None
        try:
            if lookup == "in":
                values = [target.to_python(v) for v in raw.split(",")]
                return Q(**{f"{path}__in": values})
            if lookup in ("gte", "lte"):
                bound = target.to_python(raw)
                if isinstance(bound, datetime) and timezone.is_naive(bound):
                    bound = timezone.make_aware(bound)
                return Q(**{f"{path}__{lookup}": bound})
            return Q(**{path: target.to_python(raw)})
        except ValidationError:
            return None

    def _search(
        self, qs: QuerySet[models.Model], term: str, scopes: frozenset[str]
    ) -> QuerySet[models.Model]:
        """읽을 수 있는 검색 필드만 본다. 하나도 없으면 맞는 행이 없다."""
        paths = [p for p in self.search if self.readable(p, scopes)]
        condition = Q(pk__in=[])
        for path in paths:
            end = _end_field(self.model, path)
            if not _is_sealed(end):
                condition |= Q(**{f"{path}__icontains": term})
            else:  # 봉인한 열은 정확히 일치(블라인드 인덱스)만 — 부분 일치는 못 한다
                found = _sealed_match(end, path, term)
                if found is not None:
                    condition |= found
        return qs.filter(condition) if paths else qs.none()

    def _page(
        self,
        qs: QuerySet[models.Model],
        sort_keys: list[str],
        page: int,
        page_size: int,
        principal: Principal,
    ) -> ListPage:
        pk = self.model._meta.pk
        assert pk is not None
        if not any(s.removeprefix("-") == pk.name for s in sort_keys):
            sort_keys = [*sort_keys, pk.name]
        total = qs.count()
        start = (page - 1) * page_size
        shown = self.output_fields(principal.scopes)
        rows = qs.order_by(*sort_keys).values(*shown)[start : start + page_size]
        return {
            "items": self.present(principal, [dict(row) for row in rows], shown),
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def pii_paths(self, paths: Iterable[str]) -> dict[str, str]:
        """경로 → 개인정보 종류(끝 필드 기준). privacy 앱이 없으면 비어 있다."""
        if pii_policy() is None:
            return {}
        found: dict[str, str] = {}
        for path in paths:
            last_model, name = _resolve(self.model, path)[-1]
            if (kind := pii_kind(last_model, name)) is not None:
                found[path] = kind
        return found

    def present(
        self,
        principal: Principal,
        rows: list[Row],
        shown: Sequence[str],
        *,
        target_id: object = "",
    ) -> list[Row]:
        """개인정보 표시 필드를 마스킹하고 접속기록(조회)을 남긴다. privacy 앱이 없으면 그대로.
        한 건의 상세는 `target_id` 를 넘겨 그 줄에 싣는다(목록은 건수만).

        풀 수 없는 봉인 값(`Unreadable`)은 언제나 표지 `[unreadable]` 로 바꾼다(출력 어댑터)."""
        self._report_unreadable(rows, shown)
        policy = pii_policy()
        kinds = self.pii_paths(shown)
        if policy is not None and kinds:
            for row in rows:
                for path, kind in kinds.items():
                    value = row[path]
                    row[path] = (
                        shown_value(value)
                        if isinstance(value, Unreadable)
                        else (policy.mask(kind, value))
                    )
            call_on_read(policy, principal, self.model, list(kinds), len(rows), target_id)
        for row in rows:  # 마스킹 대상이 아닌 칸의 풀 수 없는 값도 표지로
            for path in shown:
                row[path] = shown_value(row[path])
        return rows

    def _report_unreadable(self, rows: list[Row], shown: Sequence[str]) -> None:
        for row in rows:
            for path in shown:
                value = row[path]
                if isinstance(value, Unreadable):
                    last_model, name = _resolve(self.model, path)[-1]
                    report_unreadable(
                        f"{last_model._meta.label_lower}.{name}", value.key_id, row.get("id", "")
                    )

    def _groups(
        self, qs: QuerySet[models.Model], keys: list[str], principal: Principal
    ) -> GroupPage:
        counted = qs.order_by().values(*keys).annotate(_kit_count=Count("pk")).order_by(*keys)
        groups: list[Group] = []
        total = 0
        for row in counted:
            count = int(row.pop("_kit_count"))
            groups.append({"key": {k: shown_value(v) for k, v in row.items()}, "count": count})
            total += count
        # 집계 키도 출력이다 — 개인정보 필드로 묶으면 키가 원문이 된다.
        kinds = self.pii_paths(keys)
        policy = pii_policy()
        if policy is not None and kinds:
            for group in groups:
                for path, kind in kinds.items():
                    group["key"][path] = policy.mask(kind, group["key"][path])
            policy.on_read(principal, self.model, list(kinds), len(groups))
        return {"groups": groups, "total": total}


@dataclass
class _Query:
    conditions: Q = field(default_factory=Q)
    search: str = ""
    sort_keys: list[str] = field(default_factory=list)
    group_keys: list[str] = field(default_factory=list)
    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE


_CURSOR_SALT = "sandcorp_kit.listing.cursor"


class _CursorSerializer:
    def dumps(self, obj: object) -> bytes:
        return json.dumps(obj, separators=(",", ":"), cls=DjangoJSONEncoder).encode("latin-1")

    def loads(self, data: bytes) -> object:
        return json.loads(data.decode("latin-1"))


def _fingerprint(params: Mapping[str, str]) -> str:
    text = json.dumps(sorted(params.items()), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _order(path: str, desc: bool) -> OrderBy:
    """NULL 은 오름·내림 모두 뒤에(DB 마다 기본이 달라 못 박는다)."""
    return F(path).desc(nulls_last=True) if desc else F(path).asc(nulls_last=True)


def _after(keys: Sequence[tuple[str, bool, bool]], values: Sequence[object]) -> Q:
    """정렬 순서에서 `values` 행보다 뒤인 행. NULL 은 맨 뒤."""
    condition = Q(pk__in=[])
    prefix = Q()
    for (path, desc, nullable), value in zip(keys, values, strict=True):
        if value is None:
            equal = Q(**{f"{path}__isnull": True})
        else:
            strict = Q(**{f"{path}__lt" if desc else f"{path}__gt": value})
            if nullable:
                strict |= Q(**{f"{path}__isnull": True})
            condition |= prefix & strict
            equal = Q(**{path: value})
        prefix &= equal
    return condition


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
