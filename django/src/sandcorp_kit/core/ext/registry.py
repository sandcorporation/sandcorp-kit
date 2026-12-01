"""`Registry[K, V]` — 코드로 등록하는 이름 목록(M0.1 「Registry」).

- `identity(value)` 가 같으면 같은 것(모듈 재적재로 함수가 바뀌어도) — 새 값으로 갱신, 순서 유지.
- 다르면 `RegistryConflict`(`replace=True` 일 때만 바꾼다).
- `validate(key, value)` 는 `register`·`replace`·`override` 가 모두 지난다.
- 봉인: 모든 앱 `ready` 가 끝나면(`apps.ready`) 등록·새 Registry 생성은
  `ImproperlyConfigured("등록은 앱 적재 때")`.
- `override` 는 `TESTING` 일 때만, 들어간 반대 순서로만 닫힌다. override 안의 `register`
  (시험 본문의 데코레이터)는 봉인 뒤라도 그 층에 들어가고 층을 닫으면 사라진다.
- 읽기는 `Mapping`(`in`·`[]`·`items()`) — 지금 보이는 항목(override 층 반영).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.ext.errors import RegistryConflict, TestingOnly

_REGISTRIES: dict[str, Registry[object, object]] = {}
# `testing.unsealed()` 가 여는 동안만 참 — 시험이 자기 Registry·Slot 을 만들 때.
_unsealed = [False]


def sealed() -> bool:
    """초기 탐색 완료(모든 앱 `ready` 끝) 뒤인가."""
    return apps.ready and not _unsealed[0]


class RegistrySealed(ImproperlyConfigured):
    """앱 적재가 끝난 뒤 Registry 를 만들거나 등록했다. `created` — 새 Registry 를 만들려 했다
    (그 등록부의 앱이 적재 때 불리지 않았다 = 설치하지 않은 앱), 아니면 기존 등록부에 늦은 등록."""

    def __init__(self, registry: str, *, created: bool) -> None:
        what = "새 Registry" if created else "등록"
        super().__init__(
            f"{registry}: 봉인 뒤 {what} — 등록은 앱 적재 때(각 앱 ready 에서 등록 모듈을 "
            "import 한다)"
        )
        self.registry, self.created = registry, created


def testing() -> bool:
    from sandcorp_kit.core.conf import kit_settings

    return bool(kit_settings().get("TESTING", False))


def require_testing(what: str) -> None:
    if not testing():
        raise TestingOnly(f"{what} 는 SANDCORP_KIT['TESTING'] 일 때만 쓴다")


def _same(value: object) -> object:
    return value


def code_identity(func: object) -> tuple[str, str]:
    """함수·클래스의 `(__module__, __qualname__)` — 모듈을 다시 적재해도 같다."""
    return (getattr(func, "__module__", ""), getattr(func, "__qualname__", repr(func)))


@dataclass(slots=True)
class _Layer[K, V]:
    entries: dict[K, V]
    clear: bool


class Registry[K, V](Mapping[K, V]):
    def __init__(
        self,
        name: str,
        *,
        identity: Callable[[V], object] = _same,
        validate: Callable[[K, V], None] | None = None,
    ) -> None:
        if sealed():
            raise RegistrySealed(name, created=True)
        if name in _REGISTRIES:
            raise RegistryConflict(f"Registry 이름이 겹친다: {name!r}")
        self.name = name
        self.identity = identity
        self._validate = validate
        self._entries: dict[K, V] = {}
        self._layers: list[_Layer[K, V]] = []
        _REGISTRIES[name] = self  # 전역 목록은 키·값 형식을 지운다

    def __repr__(self) -> str:
        return f"Registry({self.name!r}, {len(self.all())})"

    def validate(self, key: K, value: V) -> None:
        if self._validate is not None:
            self._validate(key, value)

    def register(self, key: K, value: V, *, replace: bool = False) -> V:
        """검증 → 겹침 → 봉인 순서로 본다(틀린 선언은 봉인 여부와 무관하게 그 오류로)."""
        self.validate(key, value)
        old = self._view().get(key, _MISSING)
        if (
            old is not _MISSING and not replace and self.identity(old) != self.identity(value)  # type: ignore[arg-type]
        ):
            raise RegistryConflict(f"{self.name}: {key!r} 가 겹친다(이미 다른 것으로 등록됐다)")
        if self._layers:  # override 안(TESTING) — 그 층에
            self._layers[-1].entries[key] = value
            return value
        if sealed():
            raise RegistrySealed(self.name, created=False)
        self._entries[key] = value
        return value

    # Mapping 의 내용 비교 대신 객체 동일성(등록부는 하나뿐이다).
    __eq__ = object.__eq__
    __hash__ = object.__hash__

    def _view(self) -> dict[K, V]:
        """읽기 전용으로만 쓴다(층이 없으면 내부 사전 그대로 — 뜨거운 길의 조회)."""
        if not self._layers:
            return self._entries
        view = dict(self._entries)
        for layer in self._layers:
            if layer.clear:
                view = {}
            view.update(layer.entries)
        return view

    def __getitem__(self, key: K) -> V:
        return self._view()[key]

    def __iter__(self) -> Iterator[K]:
        return iter(self._view())

    def __len__(self) -> int:
        return len(self._view())

    def __contains__(self, key: object) -> bool:
        return key in self._view()

    def all(self) -> dict[K, V]:
        """등록 순서대로(사본)."""
        return dict(self._view())

    def override(self, entries: Mapping[K, V], *, clear: bool = False) -> _Override[K, V]:
        """시험 전용 — 더하거나 바꾼다(`validate` 를 지남). `clear=True` 면 빈 등록부에서.

        `with` 로 쓴다. 들어갈 때 검사·층 추가, 나올 때 층을 닫는다(생성기가 아니라 GC 가
        닫지 않는다 — `testing.for_this_test` 가 `isolated()` 까지 들어가 있게 둘 수 있다)."""
        require_testing(f"{self.name}.override")
        for key, value in entries.items():
            self.validate(key, value)
        return _Override(self, _Layer(dict(entries), clear))

    # isolated() 가 쓴다.
    def _snapshot(self) -> tuple[dict[K, V], list[_Layer[K, V]]]:
        return dict(self._entries), list(self._layers)

    def _restore(self, state: tuple[dict[K, V], list[_Layer[K, V]]]) -> None:
        self._entries, self._layers = dict(state[0]), list(state[1])


_MISSING = object()


class _Override[K, V]:
    def __init__(self, registry: Registry[K, V], layer: _Layer[K, V]) -> None:
        self.registry, self.layer = registry, layer

    def __enter__(self) -> None:
        self.registry._layers.append(self.layer)

    def __exit__(self, *exc: object) -> None:
        layers = self.registry._layers
        if not layers or layers[-1] is not self.layer:
            raise ImproperlyConfigured(
                f"{self.registry.name}: override 를 들어간 반대 순서로 닫지 않았다"
            )
        layers.pop()


def registries() -> dict[str, Registry[object, object]]:
    """이름 → Registry(사본)."""
    return dict(_REGISTRIES)
