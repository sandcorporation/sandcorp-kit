"""창 — 키와 끝(spec/modules/usage.md 「창」). 지금은 일 창뿐이다.

일 창은 고정 창이다: 날짜는 `USAGE["TZ"]` 달력, 키는 `YYYY-MM-DD`, 끝은 그 시간대의 다음 날 0시.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sandcorp_kit.usage.conf import timezone

DAY = "day"
WINDOWS = frozenset({DAY})


@dataclass(frozen=True, slots=True)
class Window:
    """시각 하나가 든 창. `key` 는 카운터 행의 `window_key`, `end` 는 창이 끝나는 순간(UTC)."""

    name: str
    key: str
    end: datetime


def local_date(at: datetime) -> date:
    """`at` 이 든 날짜(`USAGE["TZ"]`)."""
    return at.astimezone(timezone()).date()


def window_of(name: str, at: datetime) -> Window:
    if name != DAY:  # 규칙 선언 검사가 먼저 거른다 — 여기 오면 코드 버그
        raise ValueError(f"모르는 창: {name}")
    day = local_date(at)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=timezone())
    return Window(DAY, day.isoformat(), end.astimezone(UTC))


def retry_after(window: Window, at: datetime) -> int:
    """창이 끝날 때까지 올림 초(최소 1)."""
    return max(1, math.ceil((window.end - at).total_seconds()))
