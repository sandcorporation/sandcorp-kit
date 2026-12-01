"""시각 주입(spec/modules/core.md 「시각」). 키트 코드는 `timezone.now()` 대신 `now()` 를 쓴다.

설정 `SANDCORP_KIT["CLOCK"]` 은 인자 없이 만들 수 있는 `Clock` 의 경로(기본 `SystemClock`).
시험은 `use_clock(FixedClock(...))` 로 바꾼다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast

from django.utils import timezone
from django.utils.module_loading import import_string

from sandcorp_kit.core.conf import kit_settings


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return timezone.now()


class FixedClock:
    """멈춘 시계. `advance` 로만 움직인다."""

    def __init__(self, at: datetime | None = None) -> None:
        self.at = at or datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


_overrides: list[Clock] = []


def clock() -> Clock:
    if _overrides:
        return _overrides[-1]
    path = kit_settings().get("CLOCK", "sandcorp_kit.core.clock.SystemClock")
    return cast(Clock, import_string(str(path))())


def now() -> datetime:
    return clock().now()


@contextmanager
def use_clock(value: Clock) -> Iterator[Clock]:
    _overrides.append(value)
    try:
        yield value
    finally:
        _overrides.remove(value)
