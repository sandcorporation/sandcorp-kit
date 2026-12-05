"""시드 판 — 시드 코드의 판과 DB 에 남은 판을 견줘, 다르면 초기화를 한 번 돌린다.

배포는 마이그레이션·시드(`demo_seed`)를 돌리지만 시드는 이미 있으면 건너뛴다 — 옛 시드(고정
날짜 등)가 남은 DB 에 새 코드가 올라가도 그대로였다. 판은 시드 코드 파일의 해시라
시드를 고치면 저절로 바뀐다.
"""

from __future__ import annotations

import hashlib

from booking.management.commands import demo_seed

from public import conf, reset
from public.models import SeedStamp
from sandcorp_kit.core.clock import now


def current() -> str:
    """이 이미지의 시드 판 — 시드 코드 해시 + 오늘 기준 시드(`today`)·고정 날짜(`fixed`)."""
    with open(demo_seed.__file__, "rb") as source:
        digest = hashlib.sha256(source.read()).hexdigest()[:12]
    return f"{digest}-{'today' if conf.seed_day() is not None else 'fixed'}"


def recorded() -> str | None:
    stamp = SeedStamp.objects.order_by("-pk").first()
    return stamp.version if stamp else None


def record() -> None:
    SeedStamp.objects.all().delete()
    SeedStamp.objects.create(version=current(), seeded_at=now())


def reset_if_stale() -> bool:
    """남은 판이 다르면(없어도) 초기화하고 판을 적는다. 초기화했으면 True."""
    if recorded() == current():
        return False
    reset.reset_all()
    return True
