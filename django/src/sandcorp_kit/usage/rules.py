"""한도 규칙 — 선언·검사·읽기(spec/modules/usage.md 「한도 규칙」).

규칙 = **(범위, 측정값, 창)** + 모드. 코드(앱의 `usage.py` 가 `declare` 로 Registry
`USAGE_RULES` 에 등록)와 설정(`USAGE["RULES"]` — 새 규칙 또는 같은 `key` 의 값 덮어쓰기)에서
오고, 겹친 `key` 는 설정이 이긴다(필드 단위로 덮는다).

이 판이 받는 값은 `SUPPORTED` 가 정한다 — 범위 `tenant`·`subject`·`call_type`·`model`·`key:<이름>`,
측정값 `requests`·`tokens`·`cost_usd`(`limit` 은 요청 수·토큰 수·마이크로달러), 창
`minute`·`day`·`month`·`total`, 모드 `hard`·`soft`. 선언 검사 `kit_usage.E001` 이 그
밖의 값을 거절하고, 뒤 티켓이 이 표를 넓힌다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from fnmatch import fnmatchcase
from typing import Any, cast

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext.registry import Registry
from sandcorp_kit.usage.conf import usage_settings
from sandcorp_kit.usage.windows import WINDOWS

TENANT = "tenant"
SUBJECT = "subject"
CALL_TYPE = "call_type"
MODEL = "model"
KEY_PREFIX = "key:"
REQUESTS = "requests"
TOKENS = "tokens"
COST_USD = "cost_usd"
HARD = "hard"
SOFT = "soft"
ENTRY_HTTP = "http"
ENTRY_CALL = "call"

SUPPORTED: Mapping[str, frozenset[str]] = {
    "scope": frozenset({TENANT, SUBJECT, CALL_TYPE, MODEL}),  # + `key:<이름>`(`KEY_SCOPE`)
    "measure": frozenset({REQUESTS, TOKENS, COST_USD}),
    "window": WINDOWS,
    "mode": frozenset({HARD, SOFT}),
    "entry": frozenset({ENTRY_HTTP, ENTRY_CALL}),
}
_DEFAULTS = {"scope": TENANT, "measure": REQUESTS, "window": "day", "mode": HARD}
_KEY = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+")
KEY_NAME = re.compile(r"[a-z][a-z0-9_]*")
_GLOB = re.compile(r"[\w.:\-*?\[\]/]+")


@dataclass(frozen=True, slots=True)
class Rule:
    """한도 규칙 하나. `limit` 은 측정값의 단위(요청 수·토큰·마이크로달러 — 비용은 10⁻⁶ USD 정수)로,
    테넌트별 값이 없을 때의 기본이다."""

    key: str
    limit: int
    scope: str = TENANT
    measure: str = REQUESTS
    window: str = "day"
    # 요청 수 규칙이 세어지는 입구: `http`(미들웨어·`@usage_limited`) 또는 `call`(`record`·`check`,
    # 생략하면 `call`). 요청 수가 아닌 규칙은 입구가 없다(`None`).
    entry: str | None = None
    mode: str = HARD
    call_types: tuple[str, ...] | None = None
    models: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.entry is None and self.measure == REQUESTS:
            object.__setattr__(self, "entry", ENTRY_CALL)

    @property
    def key_name(self) -> str | None:
        """`key:<이름>` 범위의 이름(다른 범위는 `None`)."""
        return self.scope[len(KEY_PREFIX) :] if self.scope.startswith(KEY_PREFIX) else None

    def counts(self, call_type: str, model: str) -> bool:
        """이 규칙이 세는 호출인가 — `call_types`·`models` 글롭(생략하면 전부)."""
        return _matches(self.call_types, call_type) and _matches(self.models, model)


def _matches(globs: tuple[str, ...] | None, value: str) -> bool:
    return globs is None or any(fnmatchcase(value, glob) for glob in globs)


_FIELDS = frozenset(f.name for f in fields(Rule))


def problems(raw: Mapping[str, object]) -> list[str]:
    """규칙 선언 하나의 문제 목록(비면 맞다) — 시작 점검 `kit_usage.E001` 의 본문."""
    found: list[str] = []
    key = raw.get("key")
    name = key if isinstance(key, str) else repr(key)
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        found.append(f"규칙 {name}: key 는 `<영역>.<이름>` 소문자여야 한다")
    for extra in sorted(set(raw) - _FIELDS):
        found.append(f"규칙 {name}: 모르는 칸 {extra}")
    limit = raw.get("limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        found.append(f"규칙 {name}: limit 은 0 이상의 정수여야 한다({limit!r})")
    found += _scope_problems(name, raw)
    for field_name in ("measure", "window", "mode"):
        value = raw.get(field_name, _DEFAULTS[field_name])
        if value not in SUPPORTED[field_name]:
            found.append(
                f"규칙 {name}: {field_name} {value!r} — 받는 값 {sorted(SUPPORTED[field_name])}"
            )
    measure = raw.get("measure", REQUESTS)
    if raw.get("window", "day") == "minute" and measure != REQUESTS:
        found.append(f"규칙 {name}: 분 창은 요청 수 규칙만 쓴다(토큰·비용은 호출이 끝나야 안다)")
    entry = raw.get("entry")
    if entry is not None and entry not in SUPPORTED["entry"]:
        found.append(f"규칙 {name}: entry {entry!r} — 받는 값 {sorted(SUPPORTED['entry'])}")
    elif entry is not None and measure != REQUESTS:
        found.append(f"규칙 {name}: entry 는 요청 수 규칙에만 쓴다")
    for field_name in ("call_types", "models"):
        found += _glob_problems(name, field_name, raw.get(field_name))
    return found


def _scope_problems(name: str, raw: Mapping[str, object]) -> list[str]:
    scope = raw.get("scope", _DEFAULTS["scope"])
    entry = raw.get("entry") or ENTRY_CALL
    if isinstance(scope, str) and scope in SUPPORTED["scope"]:
        if scope == MODEL and entry == ENTRY_HTTP:
            return [
                f"규칙 {name}: model 범위는 entry=call 규칙에만 쓴다(HTTP 입구는 모델을 모른다)"
            ]
        return []
    if isinstance(scope, str) and scope.startswith(KEY_PREFIX):
        found: list[str] = []
        if not KEY_NAME.fullmatch(scope[len(KEY_PREFIX) :]):
            found.append(f"규칙 {name}: 키 이름이 틀렸다 {scope!r} — key:<소문자 이름>")
        if raw.get("measure", REQUESTS) != REQUESTS:
            found.append(f"규칙 {name}: key: 범위는 요청 수 규칙에만 쓴다")
        if entry != ENTRY_HTTP:
            found.append(
                f"규칙 {name}: key: 범위는 entry=http 규칙에만 쓴다(호출 입구는 키를 받지 않는다)"
            )
        return found
    allowed = [*sorted(SUPPORTED["scope"]), f"{KEY_PREFIX}<이름>"]
    return [f"규칙 {name}: scope {scope!r} — 받는 값 {allowed}"]


def _glob_problems(name: str, field_name: str, value: object) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or not value:
        return [f"규칙 {name}: {field_name} 는 글롭 문자열의 비지 않은 목록이어야 한다"]
    bad = [g for g in value if not isinstance(g, str) or not _GLOB.fullmatch(g)]
    return [f"규칙 {name}: {field_name} 글롭 형식이 틀렸다 {bad!r}"] if bad else []


def _rule_of(raw: Mapping[str, object]) -> Rule:
    values: dict[str, Any] = dict(raw)  # Any: 글롭 목록을 튜플로 바꿔 Rule 에 넘긴다
    for field_name in ("call_types", "models"):
        if values.get(field_name) is not None:
            values[field_name] = tuple(values[field_name])
    return Rule(**values)


def _validate_entry(key: str, rule: Rule) -> None:
    found = problems(_as_raw(rule))
    if found:
        raise KitConfigError("; ".join(found))
    if key != rule.key:
        raise KitConfigError(f"등록 이름 {key!r} 과 규칙 key {rule.key!r} 가 다르다")


def _as_raw(rule: Rule) -> dict[str, object]:
    return {f.name: getattr(rule, f.name) for f in fields(Rule)}


USAGE_RULES: Registry[str, Rule] = Registry("usage.rules", validate=_validate_entry)


def declare(
    key: str,
    *,
    limit: int,
    scope: str = TENANT,
    measure: str = REQUESTS,
    window: str = "day",
    entry: str | None = None,
    mode: str = HARD,
    call_types: Sequence[str] | None = None,
    models: Sequence[str] | None = None,
) -> Rule:
    """앱의 `usage.py` 에서 규칙을 선언한다(앱 적재 때). 같은 `key` 를 다른 값으로 또 선언하면
    `RegistryConflict`."""
    rule = Rule(
        key,
        limit,
        scope,
        measure,
        window,
        entry,
        mode,
        None if call_types is None else tuple(call_types),
        None if models is None else tuple(models),
    )
    USAGE_RULES.register(key, rule)
    return rule


def load() -> tuple[list[Rule], list[str]]:
    """효과 규칙(코드 + 설정, 설정이 필드 단위로 이긴다)과 선언 문제들."""
    raws: dict[str, dict[str, object]] = {
        key: _as_raw(rule) for key, rule in USAGE_RULES.all().items()
    }
    found: list[str] = []
    seen: set[str] = set()
    configured = cast(Sequence[Mapping[str, object]], usage_settings().get("RULES", ()))
    for index, entry in enumerate(configured):
        key = entry.get("key")
        if not isinstance(key, str):
            found.append(f"USAGE['RULES'][{index}]: key 가 없다")
            continue
        if key in seen:
            found.append(f"USAGE['RULES']: key 가 겹친다 {key}")
            continue
        seen.add(key)
        raws[key] = {**raws.get(key, {}), **entry}
    rules: list[Rule] = []
    for key, raw in sorted(raws.items()):
        raw.setdefault("key", key)
        errors = problems(raw)
        if errors:
            found += errors
        else:
            rules.append(_rule_of(raw))
    return rules, found


def rules() -> list[Rule]:
    """효과 규칙. 선언이 틀렸으면 `KitConfigError`(시작 점검 `kit_usage.E001` 이 먼저 알린다)."""
    effective, errors = load()
    if errors:
        raise KitConfigError("; ".join(errors))
    return effective


@dataclass(frozen=True, slots=True)
class Applied:
    """테넌트에 적용되는 규칙 하나 — 값(`limit`·`mode`·`enabled`)과 그 출처.

    읽기 순서는 테넌트 행(`UsageLimit`) → 설정(`USAGE["RULES"]`) → 코드 기본값이다. 앞 둘째·셋째는
    `load` 가 이미 `rule` 에 합쳤으므로 여기서는 테넌트 행이 있느냐만 가른다.
    """

    rule: Rule
    enabled: bool
    source: str  # `tenant`(테넌트 행) | `default`(설정·코드)
    version: int


SOURCE_TENANT = "tenant"
SOURCE_DEFAULT = "default"


def applied() -> list[Applied]:
    """효과 규칙에 문맥 테넌트의 값을 덮은 목록(꺼진 규칙 포함) — 규칙 key 순서.

    한도는 호출마다 읽으므로 값을 바꾸면 다음 호출부터 적용된다. 테넌트 값 읽기는 한 번의
    질의(테넌트 행 전부)다."""
    from sandcorp_kit.usage.models import UsageLimit

    tenant_rows = {row.rule_key: row for row in UsageLimit.objects.all()}
    found: list[Applied] = []
    for rule in rules():
        row = tenant_rows.get(rule.key)
        if row is None:
            found.append(Applied(rule, True, SOURCE_DEFAULT, 0))
        else:
            overridden = replace(rule, limit=row.limit, mode=row.mode)
            found.append(Applied(overridden, row.enabled, SOURCE_TENANT, row.version))
    return found


def active_rules() -> list[Rule]:
    """한도가 지금 이 테넌트에 걸리는 규칙 — 테넌트 값을 덮고 꺼진 규칙은 뺀다."""
    return [entry.rule for entry in applied() if entry.enabled]
