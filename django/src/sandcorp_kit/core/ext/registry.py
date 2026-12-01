"""`Registry[K, V]` — 코드로 등록하는 이름 목록(M0.1 「Registry」).

- `identity(value)` 가 같으면 같은 것(모듈 재적재로 함수가 바뀌어도) — 새 값으로 갱신, 순서 유지.
- 다르면 `RegistryConflict`(`replace=True` 일 때만 바꾼다).
- `validate(key, value)` 는 `register`·`replace`·`override` 가 모두 지난다.
- 봉인: 모든 앱 `ready` 가 끝나면(`apps.ready`) 등록·새 Registry 생성은
  `ImproperlyConfigured("등록은 앱 적재 때")`.
- `override` 는 `TESTING` 일 때만, 들어간 반대 순서로만 닫힌다.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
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


def _seal_error() -> ImproperlyConfigured:
    return ImproperlyConfigured("등록은 앱 적재 때(각 앱 ready 에서 등록 모듈을 import 한다)")


def testing() -> bool:
    from sandcorp_kit.core.conf import kit_settings

    return bool(kit_settings().get("TESTING", False))


def require_testing(what: str) -> None:
    if not testing():
        raise TestingOnly(f"{what} 는 SANDCORP_KIT['TESTING'] 일 때만 쓴다")


def _same(value: object) -> object:
    return value


@dataclass(slots=True)
class _Layer[K, V]:
    entries: dict[K, V]
    clear: bool


class Registry[K, V]:
    def __init__(
        self,
        name: str,
        *,
        identity: Callable[[V], object] = _same,
        validate: Callable[[K, V], None] | None = None,
    ) -> None:
        if sealed():
            raise _seal_error()
        if name in _REGISTRIES:
            raise RegistryConflict(f"Registry 이름이 겹친다: {name!r}")
        self.name = name
        self.identity = identity
        self._validate = validate
        self._entries: dict[K, V] = {}
        self._layers: list[_Layer[K, V]] = []
        _REGISTRIES[name] = self  # type: ignore[assignment]  # 전역 목록은 키·값 형식을 지운다

    def __repr__(self) -> str:
        return f"Registry({self.name!r}, {len(self.all())})"

    def validate(self, key: K, value: V) -> None:
        if self._validate is not None:
            self._validate(key, value)

    def register(self, key: K, value: V, *, replace: bool = False) -> V:
        if sealed():
            raise _seal_error()
        self.validate(key, value)
        old = self._entries.get(key, _MISSING)
        if (
            old is not _MISSING and not replace and self.identity(old) != self.identity(value)  # type: ignore[arg-type]
        ):
            raise RegistryConflict(f"{self.name}: {key!r} 가 이미 다른 것으로 등록됐다")
        self._entries[key] = value
        return value

    def _view(self) -> dict[K, V]:
        view = dict(self._entries)
        for layer in self._layers:
            if layer.clear:
                view = {}
            view.update(layer.entries)
        return view

    def get(self, key: K) -> V | None:
        return self._view().get(key)

    def __contains__(self, key: object) -> bool:
        return key in self._view()

    def all(self) -> dict[K, V]:
        """등록 순서대로(사본)."""
        return self._view()

    @contextmanager
    def override(self, entries: Mapping[K, V], *, clear: bool = False) -> Iterator[None]:
        """시험 전용 — 더하거나 바꾼다(`validate` 를 지남). `clear=True` 면 빈 등록부에서."""
        require_testing(f"{self.name}.override")
        for key, value in entries.items():
            self.validate(key, value)
        layer = _Layer(dict(entries), clear)
        self._layers.append(layer)
        try:
            yield
        finally:
            if not self._layers or self._layers[-1] is not layer:
                raise ImproperlyConfigured(
                    f"{self.name}: override 를 들어간 반대 순서로 닫지 않았다"
                )
            self._layers.pop()

    # isolated() 가 쓴다.
    def _snapshot(self) -> tuple[dict[K, V], list[_Layer[K, V]]]:
        return dict(self._entries), list(self._layers)

    def _restore(self, state: tuple[dict[K, V], list[_Layer[K, V]]]) -> None:
        self._entries, self._layers = dict(state[0]), list(state[1])


_MISSING = object()


def registries() -> dict[str, Registry[object, object]]:
    """이름 → Registry(사본)."""
    return dict(_REGISTRIES)
