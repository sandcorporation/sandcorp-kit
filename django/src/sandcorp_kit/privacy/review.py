"""`kit_privacy access-review` — 접속기록 점검 보고서(대량 다운로드·업무 시간 밖 조회 표시).

점검 주기는 고객 내부관리계획이 정한다(M13 「접속기록」). 설정:
`PRIVACY.REVIEW_BULK`(기본 1000건) 이상을 한 번에 가져가면 `bulk`, 업무 시간 밖(`OFFICE_HOURS`
기본 `"09:00-18:00"`, 주말 포함 — 시간대는 Django `TIME_ZONE`)이면 `off_hours`.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

BULK_ACTIONS = frozenset(
    {AccessLog.Action.DOWNLOAD, AccessLog.Action.EXPORT, AccessLog.Action.REVEAL, "view"}
)
DEFAULT_BULK = 1000
DEFAULT_HOURS = "09:00-18:00"


@dataclass(frozen=True, slots=True)
class Flagged:
    id: str
    at: str
    user_id: str
    actor_display: str
    action: str
    target_type: str
    count: int
    reason: str
    flags: tuple[str, ...]

    def as_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "at": self.at,
            "user_id": self.user_id,
            "actor_display": self.actor_display,
            "action": self.action,
            "target_type": self.target_type,
            "count": self.count,
            "reason": self.reason,
            "flags": list(self.flags),
        }


@dataclass(slots=True)
class Review:
    since: dt.datetime
    until: dt.datetime
    total: int = 0
    by_action: dict[str, int] = field(default_factory=dict)
    flagged: list[Flagged] = field(default_factory=list)
    chain_ok: bool = True
    chain_break: str = ""

    def as_json(self) -> dict[str, object]:
        return {
            "since": self.since.isoformat(),
            "until": self.until.isoformat(),
            "total": self.total,
            "by_action": dict(sorted(self.by_action.items())),
            "flagged": [f.as_json() for f in self.flagged],
            "chain_ok": self.chain_ok,
            "chain_break": self.chain_break,
        }


def _bulk_threshold() -> int:
    value = access.privacy_settings().get("REVIEW_BULK", DEFAULT_BULK)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise KitConfigError("PRIVACY.REVIEW_BULK 은 1 이상의 정수")
    return value


def _hours() -> tuple[dt.time, dt.time]:
    raw = str(access.privacy_settings().get("OFFICE_HOURS", DEFAULT_HOURS))
    try:
        start, end = (dt.time.fromisoformat(part.strip()) for part in raw.split("-", 1))
    except ValueError as error:
        raise KitConfigError(f"PRIVACY.OFFICE_HOURS 는 `09:00-18:00` 꼴: {raw!r}") from error
    if start >= end:
        raise KitConfigError("PRIVACY.OFFICE_HOURS 의 시작이 끝보다 앞서야 한다")
    return start, end


def review(since: dt.datetime | None = None, until: dt.datetime | None = None) -> Review:
    """문맥 테넌트의 `[since, until)` 기록 점검. 기본은 지난 30일. 사슬 검증도 같이 한다."""
    until = until or now() + dt.timedelta(microseconds=1)  # 지금 쌓인 줄까지(반열린 구간)
    since = since or until - dt.timedelta(days=30)
    bulk = _bulk_threshold()
    start, end = _hours()
    zone = ZoneInfo(settings.TIME_ZONE) if settings.USE_TZ else timezone.get_current_timezone()
    result = Review(since=since, until=until)
    rows = AccessLog.objects.filter(at__gte=since, at__lt=until).order_by("chain_seq")
    for row in rows.iterator():
        result.total += 1
        result.by_action[row.action] = result.by_action.get(row.action, 0) + 1
        flags: list[str] = []
        if row.action in BULK_ACTIONS and row.count >= bulk:
            flags.append("bulk")
        local = row.at.astimezone(zone)
        if not (start <= local.time() < end) or local.weekday() >= 5:
            flags.append("off_hours")
        if flags:
            result.flagged.append(
                Flagged(
                    id=row.pk,
                    at=row.at.isoformat(),
                    user_id=row.user_id,
                    actor_display=row.actor_display,
                    action=row.action,
                    target_type=row.target_type,
                    count=row.count,
                    reason=row.reason,
                    flags=tuple(flags),
                )
            )
    _, broken = access.verify()
    if broken is not None:
        result.chain_ok = False
        result.chain_break = str(broken)
    return result


def parse_day(value: str) -> dt.datetime:
    """`YYYY-MM-DD` → 그날 0시(설정 시간대). 점검 기간 인자."""
    try:
        day = dt.date.fromisoformat(value)
    except ValueError as error:
        raise KitConfigError(f"날짜는 YYYY-MM-DD: {value!r}") from error
    zone = ZoneInfo(settings.TIME_ZONE) if settings.USE_TZ else timezone.get_current_timezone()
    return dt.datetime.combine(day, dt.time.min, tzinfo=zone)
