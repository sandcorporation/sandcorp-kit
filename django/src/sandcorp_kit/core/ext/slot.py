"""`Slot[T]`·`Slots` — 바깥 구현을 꽂는 자리(M0.1).

해석·검사는 모두 `boundary` 의 같은 함수를 지난다. 이 파일은 선언과 그 위의 얇은 입구만 둔다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.ext.errors import RegistryConflict, UnknownKey
from sandcorp_kit.core.ext.registry import Registry

if TYPE_CHECKING:
    from sandcorp_kit.core.ext.adapter import AccountRef, Adapter
    from sandcorp_kit.core.models import Tenant


class Recorded(Protocol):
    """첫 효과 전에 (어댑터, 계정 `ID`)를 고정한 기록 — `Message` 등."""

    adapter: str
    account_id: str


Cardinality = Literal["single", "keyed"]
Source = Literal["tenant", "settings", "default", "implicit_fake", "override"]
SAME_NAME = "same_name"

_SLOTS: dict[str, Slot[Any]] = {}


@dataclass(frozen=True, slots=True)
class Binding:
    """`slot.describe` — 어댑터를 만들지 않고 아는 유효 바인딩(비밀 없음)."""

    slot: str
    key: str
    adapter: str
    account: str
    source: Source
    fake: bool


class Slot[T]:
    def __init__(
        self,
        name: str,
        interface: Any,  # Protocol 도 받는다(형식은 `Slot[Channel]` 주석으로)
        *,
        fake: str,
        adapters: Mapping[str, str],
        cardinality: Cardinality = "single",
        keys: Sequence[str] | None = None,
        required: bool | Sequence[str] = False,
        default: str | Mapping[str, str] | None = None,
        capabilities: Sequence[str] = (),
        requires: Mapping[str, Sequence[str]] | None = None,
        fallback: Mapping[str, str] | None = None,
        per_tenant: bool = False,
        used_keys: Callable[[], Iterable[str]] | None = None,
        active: Callable[[], bool] | None = None,
    ) -> None:
        module, _, place = name.partition(".")
        if not module or not place:
            raise ImproperlyConfigured(f"Slot 이름은 `<모듈>.<자리>`: {name!r}")
        if name in _SLOTS:
            raise RegistryConflict(f"Slot 이름이 겹친다: {name!r}")
        if cardinality == "single" and (keys is not None or fallback or used_keys):
            raise ImproperlyConfigured(f"{name}: 단수 자리에는 keys·fallback·used_keys 가 없다")
        self.name = name
        self.interface = interface
        self.cardinality: Cardinality = cardinality
        self.keys: frozenset[str] | None = None if keys is None else frozenset(keys)
        self.required = required
        self.default = default
        self.fake = fake
        self.capabilities = frozenset(capabilities)
        self.requires = {k: frozenset(v) for k, v in (requires or {}).items()}
        self.fallback = dict(fallback or {})
        self.per_tenant = per_tenant
        # 열린 keyed 에서 모듈 설정이 부르는 키(AI 경로의 제공자 이름) — 점검·기동·health 가 본다
        self.used_keys = used_keys
        # 쓰지 않는 설치에서 점검·health 가 건너뛰는 단수 자리(설정에 이름을 적으면 늘 본다)
        self.active = active
        self.adapters: Registry[str, str] = Registry(f"slot:{name}", validate=_dotted)
        for adapter, path in adapters.items():
            self.adapters.register(adapter, path)
        if fake not in self.adapters:
            raise ImproperlyConfigured(f"{name}: fake 어댑터 {fake!r} 가 이름표에 없다")
        self._overrides: list[dict[str, object]] = []
        _SLOTS[name] = self

    def __repr__(self) -> str:
        return f"Slot({self.name!r})"

    # --- 선언 ---

    def adapter(self, name: str, path: str) -> None:
        """고객 어댑터 이름표 — 고객 앱 slots.py 에서 `slot.adapter("erp", "app.adapters.Erp")`."""
        self.adapters.register(name, path)

    def is_required(self, key: str) -> bool:
        if isinstance(self.required, bool):
            return self.required
        return key in self.required

    def key_of(self, key: str | None) -> str:
        """해석에 쓰는 키 — 단수는 `""`. 닫힌 keyed 의 모르는 키는 `UnknownKey`."""
        if self.cardinality == "single":
            if key not in (None, ""):
                raise UnknownKey(f"{self.name}: 단수 자리에 키 {key!r}")
            return ""
        if not key:
            raise UnknownKey(f"{self.name}: keyed 자리는 키가 필요하다")
        if self.keys is not None and key not in self.keys:
            raise UnknownKey(f"{self.name}: 모르는 키 {key!r} (키: {', '.join(sorted(self.keys))})")
        return key

    # --- 입구(모두 boundary 로) ---

    def resolve(self, key: str | None = None) -> T:
        from sandcorp_kit.core.ext import boundary

        return boundary.resolve(self, key)

    def describe(self, key: str | None = None) -> Binding:
        from sandcorp_kit.core.ext import boundary

        return boundary.describe(self, key)

    def pin(self, key: str | None = None) -> AccountRef:
        """첫 외부 효과 전에 기록에 남길 (어댑터, 계정 `ID`) — 만들지 않는다."""
        from sandcorp_kit.core.ext import boundary

        return boundary.pin(self, key)

    def resolve_recorded(
        self, key: str | None, *, tenant: Tenant | None, adapter: str, account_id: str
    ) -> T:
        """기록이 고정한 계정으로 해석한다(지금 바인딩이 아니다)."""
        from sandcorp_kit.core.ext import boundary

        return boundary.resolve_recorded(
            self, key, tenant=tenant, adapter=adapter, account_id=account_id
        )

    def supports(
        self, capability: str, key: str | None = None, *, recorded: Recorded | None = None
    ) -> bool:
        """`recorded=` 를 주면 기록이 고정한 어댑터의 능력(빈 기록은 능력 없음)."""
        from sandcorp_kit.core.ext import boundary

        if recorded is not None:
            return capability in boundary.recorded_capabilities(self, key, recorded.adapter)
        return capability in boundary.capabilities(self, key)

    def chain(self, key: str) -> list[str]:
        """대체 사슬 — `[key, 대체 키, …]`. 언제 넘어가는지는 그 모듈이 정한다."""
        found = [self.key_of(key)]
        while found[-1] in self.fallback:
            nxt = self.fallback[found[-1]]
            if nxt in found:
                raise ImproperlyConfigured(f"{self.name}: 대체 사슬에 고리 {[*found, nxt]}")
            found.append(self.key_of(nxt))
        return found

    @contextmanager
    def override(self, instances: Mapping[str, T] | T) -> Iterator[None]:
        """시험 전용 — `{키: 인스턴스}`(단수는 인스턴스 하나). 넣는 인스턴스는 경계 ④·⑤를 지난다."""
        from sandcorp_kit.core.ext import boundary

        if self.cardinality == "single" and not isinstance(instances, Mapping):
            layer: dict[str, object] = {"": instances}
        elif isinstance(instances, Mapping):
            layer = {self.key_of(k): v for k, v in instances.items()}
        else:
            raise TypeError(f"{self.name}: keyed 자리의 override 는 {{키: 인스턴스}}")
        boundary.admit_override(self, layer)
        self._overrides.append(layer)
        try:
            yield
        finally:
            if not self._overrides or self._overrides[-1] is not layer:
                raise ImproperlyConfigured(
                    f"{self.name}: override 를 들어간 반대 순서로 닫지 않았다"
                )
            self._overrides.pop()

    def overridden(self, key: str) -> Adapter | None:
        for layer in reversed(self._overrides):
            if key in layer:
                return layer[key]  # type: ignore[return-value]  # admit_override 가 Adapter 만 들인다
        return None


def _dotted(name: str, path: str) -> None:
    if not isinstance(path, str) or "." not in path:
        raise ImproperlyConfigured(f"어댑터 {name!r} 의 값은 점 경로 문자열: {path!r}")


class Slots:
    """앱 하나의 Slot 묶음 — 앱마다 `<앱>/slots.py` 에 `SLOTS = Slots("notify", [channel])`."""

    def __init__(self, app: str, slots: Sequence[Slot[Any]]) -> None:
        for slot in slots:
            if not slot.name.startswith(app + "."):
                raise ImproperlyConfigured(
                    f"Slots({app!r}): 자리 이름이 `{app}.` 로 시작하지 않는다"
                )
        self.app = app
        self.slots = tuple(slots)

    def __iter__(self) -> Iterator[Slot[Any]]:
        return iter(self.slots)


def all_slots() -> dict[str, Slot[Any]]:
    return dict(_SLOTS)


def slot_named(name: str) -> Slot[Any] | None:
    return _SLOTS.get(name)
