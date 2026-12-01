"""바꿔 끼우기 스택 — `with use(...)` 동안만 바꾼 값을 쓴다(시각·식별자 주입의 공용 꼴).

`current()` 는 가장 안쪽 값, 없으면 None. 바꾸지 않았을 때의 기본값은 부르는 쪽이 정한다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager


class Override[T]:
    def __init__(self) -> None:
        self._stack: list[T] = []

    def current(self) -> T | None:
        return self._stack[-1] if self._stack else None

    @contextmanager
    def use(self, value: T) -> Iterator[T]:
        self._stack.append(value)
        try:
            yield value
        finally:
            self._stack.remove(value)
