"""5칸 cron 식(분 시 일 월 요일) — spec/modules/jobs.md 「cron」.

칸마다 `*`, 수, 범위 `a-b`, 목록 `a,b`, 간격 `*/n`·`a-b/n`. 요일은 0–7(0·7 이 일요일).
일·요일이 둘 다 `*` 가 아니면 둘 중 하나만 맞아도 된다(전통 cron). 시각은 `tz` 의 벽시계로
읽고, 결과는 UTC 로 돌려준다. 외부 의존성 없이 쓴다(§8).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sandcorp_kit.core.errors import InvalidArgs

_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_NAMES = ("minute", "hour", "day", "month", "weekday")
# 이만큼 거슬러 올라가도 맞는 날이 없으면 식이 맞을 수 없다(예: 2월 30일).
_SEARCH_DAYS = 366 * 8


def _field(text: str, index: int) -> frozenset[int]:
    low, high = _BOUNDS[index]
    values: set[int] = set()
    for part in text.split(","):
        body, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if body == "*":
            start, end = low, high
        elif "-" in body:
            a, b = body.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(body)
            if step_text:
                end = high
        if step < 1 or not (low <= start <= end <= high):
            raise ValueError(part)
        values.update(range(start, end + 1, step))
    if index == 4 and 7 in values:
        values.discard(7)
        values.add(0)
    return frozenset(values)


@dataclass(frozen=True, slots=True)
class Cron:
    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = 일요일
    any_day: bool
    any_weekday: bool
    tz: ZoneInfo

    def _day_matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        dom = day.day in self.days
        dow = (day.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:
            return dom and dow
        return dom or dow

    def _times(self, day: date) -> list[datetime]:
        return [
            datetime.combine(day, time(h, m), tzinfo=self.tz).astimezone(UTC)
            for h in self.hours
            for m in self.minutes
        ]

    def previous(self, at: datetime) -> datetime | None:
        """`at` 과 같거나 앞선 가장 늦은 회차(UTC). 없으면 None."""
        day = at.astimezone(self.tz).date()
        for _ in range(_SEARCH_DAYS):
            if self._day_matches(day):
                earlier = [t for t in self._times(day) if t <= at]
                if earlier:
                    return max(earlier)
            day -= timedelta(days=1)
        return None

    def next(self, after: datetime) -> datetime | None:
        """`after` 보다 뒤인 가장 이른 회차(UTC). 없으면 None."""
        day = after.astimezone(self.tz).date()
        for _ in range(_SEARCH_DAYS):
            if self._day_matches(day):
                later = [t for t in self._times(day) if t > after]
                if later:
                    return min(later)
            day += timedelta(days=1)
        return None


def parse(expr: str, tz: str = "Asia/Seoul") -> Cron:
    """식을 읽는다. 틀리면 `InvalidArgs`(`fields.cron`)."""
    parts = expr.split()
    if len(parts) != 5:
        raise InvalidArgs("cron 식은 다섯 칸이다", fields={"cron": ["invalid"]})
    sets: list[frozenset[int]] = []
    for index, part in enumerate(parts):
        try:
            sets.append(_field(part, index))
        except ValueError:
            raise InvalidArgs(
                f"cron {_NAMES[index]} 칸이 틀렸다: {part}", fields={"cron": ["invalid"]}
            ) from None
    minutes, hours, days, months, weekdays = sets
    return Cron(
        minutes=tuple(sorted(minutes)),
        hours=tuple(sorted(hours)),
        days=days,
        months=months,
        weekdays=weekdays,
        any_day=parts[2] == "*",
        any_weekday=parts[4] == "*",
        tz=ZoneInfo(tz),
    )
