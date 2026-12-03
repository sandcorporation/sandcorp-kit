"""공통 해석 경계(M0.1) — 어댑터 인스턴스가 생기거나 바인딩이 받아들여지는 모든 길이 지나는 곳.

| 단계 | 함수 |
|---|---|
| ① 선언 | `choose`·`account` |
| ② 테넌트 | `context_tenant`·`tenant_binding`·`admit_tenant` |
| ③ import | `load` |
| ④ 구조 | `structure`(클래스마다 캐시)·`account_options` |
| ⑤ 정책 | `policy` |
| ⑥ 생성 | `resolve` 끝 — ①–⑤를 다 지난 뒤에만 |

HTTP·워커·관리 명령·셸은 모두 `slot.resolve` → `resolve`, 기록 조회는 `resolve_recorded`, bind 는
`core.ext.bindings.bind` → `admit_binding`, system check·WSGI 기동 검사는 `problems()`,
`kit_check` 는
그 위에 `binding_problems()` — 같은 함수라 결과가 갈리지 않는다.
"""

from __future__ import annotations

import importlib
import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from sandcorp_kit.core.conf import kit_settings, tenancy
from sandcorp_kit.core.context import DEFAULT_TENANT_SLUG, current_tenant_or_none
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.ext.adapter import AccountRef, Adapter, make
from sandcorp_kit.core.ext.errors import (
    AdapterImportError,
    AdapterMismatch,
    BindingNotAllowed,
    DemoModeViolation,
    FakeNotAllowed,
    RecordedAccountMissing,
    SlotEmpty,
    SlotMisconfigured,
    SlotTenantRequired,
    UnknownAccount,
    UnknownAdapter,
    UnknownKey,
)
from sandcorp_kit.core.ext.registry import require_testing
from sandcorp_kit.core.ext.slot import SAME_NAME, Binding, Slot, Source, all_slots

if TYPE_CHECKING:
    from sandcorp_kit.core.models import Tenant

DEFAULT_ACCOUNT = "default"
ALL_TENANTS = "*"


# --- ⑤ 정책 설정 ---


@dataclass(frozen=True, slots=True)
class Policy:
    demo: bool
    demo_live: bool
    allow_fake: bool
    testing: bool

    @property
    def fake_allowed(self) -> bool:
        return self.demo or self.allow_fake or self.testing


def current_policy() -> Policy:
    """`DEMO_MODE`·`DEMO_LIVE`·`ALLOW_FAKE`·`TESTING` — **`DEBUG` 는 보지 않는다**."""
    kit = kit_settings()
    return Policy(
        demo=_flag(kit, "DEMO_MODE"),
        demo_live=_flag(kit, "DEMO_LIVE"),
        allow_fake=_flag(kit, "ALLOW_FAKE"),
        testing=_flag(kit, "TESTING"),
    )


def _flag(kit: Mapping[str, object], name: str) -> bool:
    """깃발은 `True`·`False` 만 — `bool("false")` 는 참이라 문자열·숫자는 설정 오류."""
    value = kit.get(name, False)
    if not isinstance(value, bool):
        raise SlotMisconfigured(
            f"SANDCORP_KIT[{name!r}] 는 True·False 다 — 받은 값 {value!r}"
            "(환경 변수는 설정 파일에서 비교해 bool 로)"
        )
    return value


def policy(slot: Slot[Any], cls: type[Adapter], name: str) -> None:
    """⑤ — `DEMO_MODE` 에서 fake 아님, 「fake 허용」 없는 fake 를 거부한다."""
    rule = current_policy()
    if rule.demo and rule.demo_live:
        raise DemoModeViolation("DEMO_MODE 와 DEMO_LIVE 가 함께 켜졌다")
    if rule.demo and not cls.fake:
        raise DemoModeViolation(f"{slot.name}: DEMO_MODE 에서 fake 아닌 어댑터 {name!r}")
    if cls.fake and not rule.fake_allowed:
        raise FakeNotAllowed(
            f"{slot.name}: fake 어댑터 {name!r} — DEMO_MODE·ALLOW_FAKE 가 꺼져 있다"
            "(DEBUG 는 보지 않는다)"
        )


# --- ① 선언 ---


@dataclass(frozen=True, slots=True)
class Choice:
    slot: str
    key: str
    adapter: str
    alias: str
    source: Source


def _slot_settings(slot: Slot[Any]) -> object:
    slots = kit_settings().get("SLOTS", {})
    if not isinstance(slots, Mapping):
        raise SlotMisconfigured("SANDCORP_KIT['SLOTS'] 는 사전이다")
    return cast(Mapping[str, object], slots).get(slot.name)


def parse_binding(slot: Slot[Any], key: str, value: object) -> tuple[str, str]:
    """바인딩 값 → (어댑터 이름, 계정 별칭). 이름표에 없는 어댑터는 `UnknownAdapter`."""
    where = f"{slot.name}[{key}]" if key else slot.name
    if isinstance(value, str) and value:
        name, alias = value, DEFAULT_ACCOUNT
    elif isinstance(value, Mapping) and set(value) <= {"adapter", "account"}:
        got, alias = value.get("adapter"), value.get("account", DEFAULT_ACCOUNT)
        if not (isinstance(got, str) and got and isinstance(alias, str) and alias):
            raise SlotMisconfigured(f"{where}: 바인딩 형식이 틀렸다 {value!r}")
        name = got
    else:
        raise SlotMisconfigured(
            f"{where}: 바인딩은 어댑터 이름 또는 {{'adapter', 'account'}} — {value!r}"
        )
    if name not in slot.adapters:
        known = ", ".join(sorted(slot.adapters.all()))
        raise UnknownAdapter(f"{where}: 모르는 어댑터 {name!r} (등록된 이름: {known})")
    return name, alias


def settings_bindings(slot: Slot[Any]) -> dict[str, object]:
    """설정 `SLOTS` 의 그 자리 — 키 → 바인딩 값(단수는 키 `""`)."""
    value = _slot_settings(slot)
    if value is None:
        return {}
    if slot.cardinality == "single":
        return {"": value}
    if not isinstance(value, Mapping):
        raise SlotMisconfigured(f"{slot.name}: keyed 자리의 설정은 {{키: 바인딩}}")
    out: dict[str, object] = {}
    for key, binding in cast(Mapping[str, object], value).items():
        out[slot.key_of(key)] = binding
    return out


def _default_for(slot: Slot[Any], key: str) -> str | None:
    default = slot.default
    if default is None:
        return None
    if isinstance(default, str):
        if default == SAME_NAME:
            return key if key in slot.adapters else None
        return default
    return default.get(key)


def choose(slot: Slot[Any], key: str | None, bound: tuple[str, str] | None = None) -> Choice:
    """① 해석 순서 — 테넌트 바인딩(`bound` — `tenant_binding` 이 읽은 (어댑터, 별칭)) → 설정
    `SLOTS`(키 단위) → Slot `default` → Slot `fake`.

    빈 `required` 는 `SlotEmpty`."""
    k = slot.key_of(key)
    if bound is not None:
        name, alias = parse_binding(slot, k, {"adapter": bound[0], "account": bound[1]})
        return Choice(slot.name, k, name, alias, "tenant")
    configured = settings_bindings(slot)
    if k in configured:
        name, alias = parse_binding(slot, k, configured[k])
        return Choice(slot.name, k, name, alias, "settings")
    default = _default_for(slot, k)
    if default is not None:
        name, alias = parse_binding(slot, k, default)
        return Choice(slot.name, k, name, alias, "default")
    if slot.keys is None and slot.cardinality == "keyed":
        raise UnknownKey(f"{slot.name}: 어댑터 이름표에도 SLOTS 에도 없는 키 {k!r}")
    if slot.is_required(k):
        raise SlotEmpty(f"{slot.name}{f'[{k}]' if k else ''}: 필수 자리가 비었다")
    return Choice(slot.name, k, slot.fake, DEFAULT_ACCOUNT, "implicit_fake")


def accounts_of(slot: Slot[Any], adapter: str) -> Mapping[str, Mapping[str, object]]:
    adapters = kit_settings().get("ADAPTERS", {})
    if not isinstance(adapters, Mapping):
        raise SlotMisconfigured("SANDCORP_KIT['ADAPTERS'] 는 사전이다")
    by_slot = cast(Mapping[str, object], adapters).get(slot.name, {})
    if not isinstance(by_slot, Mapping):
        raise SlotMisconfigured(f"ADAPTERS[{slot.name!r}] 는 사전이다")
    found = cast(Mapping[str, object], by_slot).get(adapter, {})
    if not isinstance(found, Mapping):
        raise SlotMisconfigured(f"ADAPTERS[{slot.name!r}][{adapter!r}] 는 별칭 → 계정 사전이다")
    return cast(Mapping[str, Mapping[str, object]], found)


def account(slot: Slot[Any], adapter: str, alias: str) -> tuple[AccountRef, Mapping[str, object]]:
    """① 계정 — (자리, 어댑터, 별칭) → (계정 참조, 옵션). 항목 없는 `default` 는 빈 옵션.

    같은 (자리, 어댑터) 안에서 `ID` 가 겹치면 구조 오류.
    """
    accounts = accounts_of(slot, adapter)
    entry = accounts.get(alias)
    if entry is None:
        if alias == DEFAULT_ACCOUNT:
            return AccountRef(slot.name, adapter, alias, DEFAULT_ACCOUNT), {}
        known = ", ".join(sorted(accounts)) or "없음"
        raise UnknownAccount(f"{slot.name}/{adapter}: 모르는 계정 별칭 {alias!r} (별칭: {known})")
    seen: dict[str, str] = {}
    for other, item in accounts.items():
        ident = _account_id(slot, adapter, other, item)
        if ident in seen:
            raise SlotMisconfigured(
                f"{slot.name}/{adapter}: 계정 ID {ident!r} 가 {seen[ident]!r}·{other!r} 에 겹친다"
            )
        seen[ident] = other
    options = entry.get("OPTIONS", {})
    if not isinstance(options, Mapping):
        raise SlotMisconfigured(f"{slot.name}/{adapter}/{alias}: OPTIONS 는 사전이다")
    ident = _account_id(slot, adapter, alias, entry)
    _tenants(slot, adapter, alias, entry)
    return AccountRef(slot.name, adapter, alias, ident), cast(Mapping[str, object], options)


def _tenants(slot: Slot[Any], adapter: str, alias: str, entry: object) -> frozenset[str] | None:
    """계정 `TENANTS` — 허용 slug 집합, `None` 은 명시 공용 `"*"`.

    다중 테넌트에서 `per_tenant` 자리의 계정은 필수, 그 밖에는 생략하면 `"*"`."""
    where = f"{slot.name}/{adapter}/{alias}"
    value = cast(Mapping[str, object], entry).get("TENANTS") if isinstance(entry, Mapping) else None
    if value is None:
        if slot.per_tenant and tenancy() == "multi":
            raise SlotMisconfigured(
                f'{where}: 다중 테넌트의 per_tenant 자리 계정은 TENANTS 가 필수다(목록 또는 "*")'
            )
        return None
    if value == ALL_TENANTS:
        return None
    if isinstance(value, list | tuple) and all(isinstance(v, str) and v for v in value):
        return frozenset(cast(list[str], value))
    raise SlotMisconfigured(f'{where}: TENANTS 는 slug 목록 또는 "*" — {value!r}')


def tenants_of(slot: Slot[Any], adapter: str, alias: str) -> frozenset[str] | None:
    """계정의 허용 테넌트(`None` = 모두). 항목 없는 `default` 별칭은 모두(바깥 계정이 없다)."""
    entry = accounts_of(slot, adapter).get(alias)
    if entry is None:
        return None
    return _tenants(slot, adapter, alias, entry)


def alias_for_id(slot: Slot[Any], adapter: str, account_id: str) -> str:
    """기록의 계정 `ID` → 지금 설정의 별칭. 없으면 `RecordedAccountMissing`(다른 계정으로 대신하지
    않는다 — 별칭을 다른 바깥 계정에 다시 쓴 경우 포함)."""
    if adapter not in slot.adapters:
        raise RecordedAccountMissing(f"{slot.name}: 기록의 어댑터 {adapter!r} 가 이름표에 없다")
    for alias, entry in accounts_of(slot, adapter).items():
        if _account_id(slot, adapter, alias, entry) == account_id:
            return alias
    if account_id == DEFAULT_ACCOUNT and DEFAULT_ACCOUNT not in accounts_of(slot, adapter):
        return DEFAULT_ACCOUNT  # 항목 없는 default 계정(fake 등)의 ID 는 "default"
    raise RecordedAccountMissing(
        f"{slot.name}/{adapter}: 기록의 계정 ID {account_id!r} 가 설정에 없다"
    )


# --- ② 테넌트 ---


def context_tenant(slot: Slot[Any]) -> Tenant | None:
    """해석할 문맥 테넌트. 다중 테넌트에서 `per_tenant` 자리를 문맥 없이 해석하면
    `SlotTenantRequired`. 단일 테넌트는 `None`(테넌트 바인딩 없음, `TENANTS` 는 기본 slug)."""
    if tenancy() != "multi":
        return None
    tenant = current_tenant_or_none()
    if tenant is None and slot.per_tenant:
        raise SlotTenantRequired(f"{slot.name}: 다중 테넌트에서 문맥 테넌트 없이 해석할 수 없다")
    return tenant


def tenant_binding(slot: Slot[Any], key: str, tenant: Tenant | None) -> tuple[str, str] | None:
    """그 테넌트의 `SlotBinding`(어댑터, 별칭) — `per_tenant` 자리·다중 테넌트만."""
    if tenant is None or not slot.per_tenant:
        return None
    from sandcorp_kit.core.models import SlotBinding

    row = (
        SlotBinding.objects.filter(slot=slot.name, key=key)
        .values_list("adapter", "account")
        .first()
    )
    return None if row is None else (row[0], row[1])


def tenant_slug(tenant: Tenant | None) -> str:
    return DEFAULT_TENANT_SLUG if tenant is None else tenant.slug


def admit_tenant(slot: Slot[Any], ref: AccountRef, tenant: Tenant | None, *, entrance: str) -> None:
    """② 해석·기록 해석 — 테넌트가 계정 `TENANTS` 밖이면 `BindingNotAllowed` + 보안 기록."""
    allowed = tenants_of(slot, ref.adapter, ref.alias)
    if allowed is None:
        return
    if tenancy() == "multi" and tenant is None:
        _security("binding_not_allowed", ref, None, entrance)
        raise BindingNotAllowed(
            f"{ref.slot}/{ref.adapter}/{ref.alias}: 테넌트 목록이 있는 계정은 문맥 테넌트 필요"
        )
    slug = tenant_slug(tenant)
    if slug not in allowed:
        _security("binding_not_allowed", ref, tenant, entrance)
        raise BindingNotAllowed(
            f"{ref.slot}/{ref.adapter}/{ref.alias}: 테넌트 {slug!r} 는 이 계정의 TENANTS 밖이다"
        )


def _security(reason: str, ref: AccountRef, tenant: Tenant | None, entrance: str) -> None:
    """보안 기록 `core.slot.denied` — 감사 모듈이 없으면 건너뛴다(비밀 없음)."""
    from django.apps import apps

    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.security import record_security

    record_security(
        "core.slot.denied",
        reason,
        meta={
            "slot": ref.slot,
            "adapter": ref.adapter,
            "account": ref.alias,
            "account_id": ref.id,
            "entrance": entrance,
        },
        tenant_id=None if tenant is None else str(tenant.pk),
    )


def _account_id(slot: Slot[Any], adapter: str, alias: str, entry: object) -> str:
    if not isinstance(entry, Mapping):
        raise SlotMisconfigured(f"{slot.name}/{adapter}/{alias}: 계정은 사전이다")
    ident = cast(Mapping[str, object], entry).get("ID")
    if not isinstance(ident, str) or not ident:
        raise SlotMisconfigured(
            f"{slot.name}/{adapter}/{alias}: 계정 ID 가 없다(불변 바깥 계정 ID)"
        )
    return ident


# --- ③ import ---


def load(slot: Slot[Any], adapter: str) -> type[Adapter]:
    """③ 고른 어댑터 클래스만 import 한다."""
    path = slot.adapters.get(adapter)
    if path is None:
        raise UnknownAdapter(f"{slot.name}: 모르는 어댑터 {adapter!r}")
    module_path, _, attr = path.rpartition(".")
    try:
        module = importlib.import_module(module_path)
    except ImportError as error:
        missing = error.name or str(error)
        raise AdapterImportError(
            f"{slot.name}/{adapter}: {path} 를 불러오지 못했다 — 모듈 {missing!r} 가 없다. "
            "그 어댑터가 쓰는 sandcorp-kit extras 를 설치한다"
        ) from error
    cls = getattr(module, attr, None)
    if not (isinstance(cls, type) and issubclass(cls, Adapter)):
        raise AdapterMismatch(f"{slot.name}/{adapter}: {path} 는 Adapter 하위 클래스가 아니다")
    return cls


# --- ④ 구조 ---

_structure_cache: dict[tuple[str, type[Adapter]], str | None] = {}


def _members(interface: type) -> dict[str, Callable[..., object]]:
    found: dict[str, Callable[..., object]] = {}
    for klass in reversed(interface.__mro__):
        if klass in (object,) or klass.__module__ == "typing":
            continue
        for attr, value in vars(klass).items():
            if not attr.startswith("_") and inspect.isfunction(value):
                found[attr] = value
    return found


def _params(func: Callable[..., object]) -> list[tuple[str, inspect._ParameterKind]]:
    params = list(inspect.signature(func).parameters.values())[1:]  # self 빼고
    return [(p.name, p.kind) for p in params]


def _class_problem(slot: Slot[Any], cls: type[Adapter]) -> str | None:
    if "fake" not in {a for k in cls.__mro__ for a in vars(k)} or not isinstance(
        getattr(cls, "fake", None), bool
    ):
        return f"{cls.__qualname__}: fake 선언이 없다"
    if cls.__name__.startswith("Fake") and not cls.fake:
        return f"{cls.__qualname__}: 이름이 Fake 로 시작하는데 fake=False"
    extra = cls.capabilities - slot.capabilities
    if extra:
        return f"{cls.__qualname__}: 자리 {slot.name} 에 없는 능력 {sorted(extra)}"
    for attr, method in _members(slot.interface).items():
        mine = getattr(cls, attr, None)
        if not callable(mine):
            return f"{cls.__qualname__}: 인터페이스 메서드 {attr} 가 없다"
        try:
            if _params(mine) != _params(method):
                return f"{cls.__qualname__}.{attr}: 매개변수가 인터페이스와 다르다"
        except (TypeError, ValueError):
            return f"{cls.__qualname__}.{attr}: 서명을 읽을 수 없다"
    return None


def structure(slot: Slot[Any], key: str, cls: type[Adapter]) -> None:
    """④ 클래스 규약(캐시) + 그 키의 요구 능력."""
    cache_key = (slot.name, cls)
    if cache_key not in _structure_cache:
        _structure_cache[cache_key] = _class_problem(slot, cls)
    problem = _structure_cache[cache_key]
    if problem:
        raise AdapterMismatch(problem)
    missing = slot.requires.get(key, frozenset()) - cls.capabilities
    if missing:
        raise AdapterMismatch(
            f"{slot.name}[{key}]: {cls.__qualname__} 에 요구 능력 {sorted(missing)} 가 없다"
        )


def account_options(cls: type[Adapter], ref: AccountRef, options: Mapping[str, object]) -> None:
    """④ `required_options` ⊆ 계정 `OPTIONS`(빈 값은 없는 것)."""
    missing = sorted(k for k in cls.required_options if options.get(k) in (None, ""))
    if missing:
        raise AdapterMismatch(
            f"{ref.slot}/{ref.adapter}/{ref.alias}: 계정 OPTIONS 에 {missing} 가 없다"
        )


# --- 입구 ---


def resolve[T](slot: Slot[T], key: str | None) -> T:
    """①–⑥. HTTP·워커·관리 명령·셸의 해석이 모두 이것이다."""
    s = cast(Slot[Any], slot)
    guard_effect(f"{s.name} resolve")  # 구독자 배달 중이면 효과 입구에서 막는다(M0.2 ⑤)
    k = s.key_of(key)
    instance = s.overridden(k)
    if instance is not None:
        policy(s, type(instance), type(instance).__name__)  # 시작 뒤 정책이 바뀌어도
        return cast(T, instance)
    tenant = context_tenant(s)
    choice = choose(s, k, tenant_binding(s, k, tenant))
    ref, options = account(s, choice.adapter, choice.alias)
    admit_tenant(s, ref, tenant, entrance="resolve")
    cls = load(s, choice.adapter)
    structure(s, k, cls)
    account_options(cls, ref, options)
    policy(s, cls, choice.adapter)
    return cast(T, make(cls, options, account=ref))  # ⑥


def pin(slot: Slot[Any], key: str | None) -> AccountRef:
    """첫 외부 효과 전에 고정할 (어댑터, 계정 `ID`) — `resolve` 의 ①–⑤(생성 없이).

    override 인스턴스는 그 클래스 이름·계정으로 고정한다(시험)."""
    k = slot.key_of(key)
    instance = slot.overridden(k)
    if instance is not None:
        policy(slot, type(instance), type(instance).__name__)
        return instance.account
    tenant = context_tenant(slot)
    choice = choose(slot, k, tenant_binding(slot, k, tenant))
    ref, options = account(slot, choice.adapter, choice.alias)
    admit_tenant(slot, ref, tenant, entrance="resolve")
    cls = load(slot, choice.adapter)
    structure(slot, k, cls)
    account_options(cls, ref, options)
    policy(slot, cls, choice.adapter)
    return ref


def resolve_recorded[T](
    slot: Slot[T], key: str | None, *, tenant: Tenant | None, adapter: str, account_id: str
) -> T:
    """기록 조회(재조회·상태 조회·웹훅 재조회) — 기록이 고정한 (어댑터, 계정 `ID`)로 ①–⑥.

    지금 테넌트 바인딩을 보지 않는다. 계정이 설정에 없으면 `RecordedAccountMissing`, 그 테넌트가
    `TENANTS` 밖이면 `BindingNotAllowed`. 시험 override 는 그대로 쓴다."""
    s = cast(Slot[Any], slot)
    guard_effect(f"{s.name} resolve_recorded")
    k = s.key_of(key)
    instance = s.overridden(k)
    if instance is not None:
        policy(s, type(instance), type(instance).__name__)
        return cast(T, instance)
    if not adapter or not account_id:
        raise RecordedAccountMissing(f"{s.name}[{k}]: 기록에 고정된 계정이 없다(kit_slots assign)")
    alias = alias_for_id(s, adapter, account_id)
    ref, options = account(s, adapter, alias)
    admit_tenant(s, ref, tenant if tenancy() == "multi" else None, entrance="recorded")
    cls = load(s, adapter)
    structure(s, k, cls)
    account_options(cls, ref, options)
    policy(s, cls, adapter)
    return cast(T, make(cls, options, account=ref))  # ⑥


def admit_binding(
    slot: Slot[Any], key: str, adapter: str, alias: str, tenant: Tenant
) -> AccountRef:
    """bind — ①–⑤(생성 없이). ② 위반은 호출자(`bind`)가 `AccountNotAllowed` 로 바꾼다."""
    if not slot.per_tenant:
        raise SlotMisconfigured(f"{slot.name}: per_tenant 자리가 아니다(설정 SLOTS 로 바꾼다)")
    k = slot.key_of(key)
    parse_binding(slot, k, {"adapter": adapter, "account": alias})
    ref, options = account(slot, adapter, alias)
    allowed = tenants_of(slot, adapter, alias)
    if allowed is not None and tenant.slug not in allowed:
        raise BindingNotAllowed(
            f"{slot.name}/{adapter}/{alias}: 테넌트 {tenant.slug!r} 는 TENANTS 밖이다"
        )
    cls = load(slot, adapter)
    structure(slot, k, cls)
    account_options(cls, ref, options)
    policy(slot, cls, adapter)
    return ref


def build(slot: Slot[Any], adapter: str, alias: str) -> Adapter:
    """계정 하나의 인스턴스(①–⑥, 키 없이) — health 가 키에 묶이지 않은 계정을 부를 때만 쓴다."""
    ref, options = account(slot, adapter, alias)
    cls = load(slot, adapter)
    structure(slot, "", cls)
    account_options(cls, ref, options)
    policy(slot, cls, adapter)
    return make(cls, options, account=ref)  # ⑥


def describe(slot: Slot[Any], key: str | None) -> Binding:
    """유효 바인딩 — 클래스를 import 해 `fake` 를 읽지만 만들지 않는다."""
    k = slot.key_of(key)
    instance = slot.overridden(k)
    if instance is not None:
        cls = type(instance)
        return Binding(
            slot.name, k, cls.name or cls.__name__, DEFAULT_ACCOUNT, "override", cls.fake
        )
    choice = choose(slot, k, _tenant_binding_if_any(slot, k))
    cls = load(slot, choice.adapter)
    return Binding(slot.name, k, choice.adapter, choice.alias, choice.source, cls.fake)


def _tenant_binding_if_any(slot: Slot[Any], key: str) -> tuple[str, str] | None:
    """`describe`·`supports` — 문맥 테넌트가 있으면 그 바인딩, 없으면 설정만(거부하지 않는다)."""
    if tenancy() != "multi" or not slot.per_tenant:
        return None
    return tenant_binding(slot, key, current_tenant_or_none())


def capabilities(slot: Slot[Any], key: str | None) -> frozenset[str]:
    k = slot.key_of(key)
    instance = slot.overridden(k)
    if instance is not None:
        return type(instance).capabilities
    return load(slot, choose(slot, k, _tenant_binding_if_any(slot, k)).adapter).capabilities


def recorded_capabilities(slot: Slot[Any], key: str | None, adapter: str) -> frozenset[str]:
    """`supports(…, recorded=)` — 기록이 고정한 어댑터의 능력(지금 바인딩이 아니다)."""
    instance = slot.overridden(slot.key_of(key))
    if instance is not None:
        return type(instance).capabilities
    if not adapter:
        return frozenset()
    return load(slot, adapter).capabilities


def admit_override(slot: Slot[Any], layer: Mapping[str, object]) -> None:
    """시험 override — `TESTING` 일 때만, 인스턴스는 ④·⑤."""
    require_testing(f"{slot.name}.override")
    for key, instance in layer.items():
        if not isinstance(instance, Adapter):
            raise AdapterMismatch(f"{slot.name}[{key}]: override 값은 Adapter 인스턴스")
        cls = type(instance)
        structure(slot, key, cls)
        policy(slot, cls, cls.__name__)


# --- 점검(system check·WSGI 기동) — ①–⑤, 생성 없이 ---

Kind = Literal["structure", "policy"]


@dataclass(frozen=True, slots=True)
class Problem:
    kind: Kind
    slot: str
    message: str


def slot_keys(slot: Slot[Any]) -> list[str]:
    """점검·목록이 보는 키.

    단수는 `""`, 닫힌 keyed 는 선언 키, 열린 keyed 는 설정·기본·`used_keys`."""
    if slot.cardinality == "single":
        if slot.active is not None and not slot.active() and _slot_settings(slot) is None:
            return []  # 쓰지 않는 자리 — 기본(암묵 fake)을 점검하지 않는다
        return [""]
    if slot.keys is not None:
        if slot.active is not None and not slot.active():
            # 쓰지 않는 닫힌 keyed — 설정에 적은 키만 본다(안 적은 키의 암묵 fake 는 안 본다)
            return sorted(k for k in slot.keys if k in settings_bindings(slot))
        return sorted(slot.keys)
    named = set(settings_bindings(slot))
    if isinstance(slot.default, Mapping):
        named |= set(slot.default)
    if slot.used_keys is not None:
        # 모르는 이름(설정에도 `same_name` 이름표에도 없음)은 그 모듈 점검이 자기 번호로 알린다
        named |= {k for k in slot.used_keys() if k in named or _default_for(slot, k) is not None}
    return sorted(named)


def check_binding(slot: Slot[Any], key: str) -> None:
    """키 하나의 유효 바인딩을 ①–⑤로 본다(생성 없이).

    기본(`default`)으로 채운 키는 계정 항목이 있을 때만 계정 옵션(④ `required_options`)을 본다 —
    쓰지 않는 기본 채널(예: 문자를 안 쓰는 배포의 솔라피) 때문에 기동이 막히지 않게. 그 키를 실제로
    해석하면 `resolve` 가 같은 검사로 막는다.
    """
    choice = choose(slot, key)
    cls = load(slot, choice.adapter)
    structure(slot, key, cls)
    has_entry = choice.alias in accounts_of(slot, choice.adapter)
    if choice.source == "settings" or has_entry:
        ref, options = account(slot, choice.adapter, choice.alias)
        account_options(cls, ref, options)
    policy(slot, cls, choice.adapter)


def problems() -> list[Problem]:
    found: list[Problem] = []
    kit = kit_settings()
    try:
        rule = current_policy()
    except SlotMisconfigured as error:
        return [Problem("policy", "", str(error))]  # 깃발을 못 읽으면 자리마다 같은 오류
    if rule.demo and rule.demo_live:
        found.append(Problem("policy", "", "DEMO_MODE 와 DEMO_LIVE 가 함께 켜졌다"))
    slots = all_slots()
    for section in ("SLOTS", "ADAPTERS"):
        named = kit.get(section, {})
        if isinstance(named, Mapping):
            for name in named:
                if name not in slots:
                    found.append(
                        Problem("structure", str(name), f"{section}: 모르는 자리 {name!r}")
                    )
    for slot in slots.values():
        found.extend(_slot_problems(slot))
    return found


def _slot_problems(slot: Slot[Any]) -> list[Problem]:
    found: list[Problem] = []

    def note(error: SlotMisconfigured | Exception) -> None:
        kind: Kind = (
            "policy" if isinstance(error, DemoModeViolation | FakeNotAllowed) else "structure"
        )
        found.append(Problem(kind, slot.name, str(error)))

    try:
        keys = slot_keys(slot)
    except SlotMisconfigured as error:
        note(error)
        return found
    for key in keys:
        try:
            check_binding(slot, key)
        except SlotMisconfigured as error:
            note(error)
    for key in slot.fallback:
        try:
            slot.chain(key)
        except Exception as error:
            note(error)
    adapters = kit_settings().get("ADAPTERS", {})
    if isinstance(adapters, Mapping):
        mine = cast(Mapping[str, object], adapters).get(slot.name, {})
        if isinstance(mine, Mapping):
            for adapter, accounts in cast(Mapping[str, object], mine).items():
                if adapter not in slot.adapters:
                    found.append(
                        Problem("structure", slot.name, f"ADAPTERS: 모르는 어댑터 {adapter!r}")
                    )
                    continue
                if isinstance(accounts, Mapping):
                    for alias in accounts:
                        try:
                            account(slot, adapter, str(alias))
                        except SlotMisconfigured as error:
                            note(error)
    return list(dict.fromkeys(found))  # 같은 계정 ID 겹침이 별칭마다 나는 것을 하나로
