"""창 — 키와 끝(spec/modules/usage.md 「창」). 분·일·월·누적, 모두 고정 창이다.

- `minute`: 에포크 분. 키 `m<에포크 분>`, 끝은 다음 분 0초. 요청 수 규칙만 쓴다.
- `day`: `USAGE["TZ"]` 달력의 날. 키 `YYYY-MM-DD`, 끝은 그 시간대의 다음 날 0시.
- `month`: `USAGE["TZ"]` 달력의 달. 키 `YYYY-MM`, 끝은 다음 달 1일 0시.
- `total`: 누적. 키 `-`, 끝 없음(`Retry-After` 도 없다).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sandcorp_kit.usage.conf import timezone

MINUTE = "minute"
DAY = "day"
MONTH = "month"
TOTAL = "total"
WINDOWS = frozenset({MINUTE, DAY, MONTH, TOTAL})
# 캐시 길(`REQUESTS_BACKEND="cache"`)이 키에 거는 TTL 의 여유 — 창 길이에 더한다.
CACHE_MARGIN_SECONDS = 60
MINUTE_SECONDS = 60


@dataclass(frozen=True, slots=True)
class Window:
    """시각 하나가 든 창. `key` 는 카운터 행의 `window_key`, `end` 는 창이 끝나는 순간(UTC,
    누적 창은 `None`)."""

    name: str
    key: str
    end: datetime | None


def local_date(at: datetime) -> date:
    """`at` 이 든 날짜(`USAGE["TZ"]`)."""
    return at.astimezone(timezone()).date()


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=timezone()).astimezone(UTC)


def window_of(name: str, at: datetime) -> Window:
    if name == MINUTE:
        minute = int(at.timestamp()) // MINUTE_SECONDS
        end = datetime.fromtimestamp((minute + 1) * MINUTE_SECONDS, tz=UTC)
        return Window(MINUTE, f"m{minute}", end)
    if name == DAY:
        day = local_date(at)
        return Window(DAY, day.isoformat(), _local_midnight(day + timedelta(days=1)))
    if name == MONTH:
        day = local_date(at)
        first_of_next = date(day.year + day.month // 12, day.month % 12 + 1, 1)
        return Window(MONTH, f"{day.year:04d}-{day.month:02d}", _local_midnight(first_of_next))
    if name == TOTAL:
        return Window(TOTAL, "-", None)
    raise ValueError(f"모르는 창: {name}")  # 규칙 선언 검사가 먼저 거른다 — 여기 오면 코드 버그


def retry_after(window: Window, at: datetime) -> int | None:
    """창이 끝날 때까지 올림 초(최소 1). 누적 창은 끝이 없어 `None`."""
    if window.end is None:
        return None
    return max(1, math.ceil((window.end - at).total_seconds()))


def cache_ttl(window: Window) -> int:
    """캐시 길 키의 TTL(초) — 창 길이 + 여유. 분 창만 캐시 길을 탄다."""
    if window.name != MINUTE:
        raise ValueError("캐시 길은 분 창만 쓴다")
    return MINUTE_SECONDS + CACHE_MARGIN_SECONDS
