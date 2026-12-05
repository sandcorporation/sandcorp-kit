"""`SANDCORP_KIT["USAGE"]` 읽기 — `TZ`·`PRICES`·`RULES`(spec/modules/usage.md 「설정」).

부를 때마다 읽는다(시험이 `override_settings` 로 바꿀 수 있게).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import KitConfigError

DEFAULT_TZ = "Asia/Seoul"


def usage_settings() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("USAGE", {}))


def timezone() -> ZoneInfo:
    """일 창·일 버킷 날짜의 시간대(기본 `Asia/Seoul`)."""
    name = str(usage_settings().get("TZ", DEFAULT_TZ))
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise KitConfigError(f"SANDCORP_KIT['USAGE']['TZ'] 를 모른다: {name!r}") from error


BACKEND_DB = "db"
BACKEND_CACHE = "cache"
REQUESTS_BACKENDS = (BACKEND_DB, BACKEND_CACHE)


def requests_backend() -> str:
    """`USAGE["REQUESTS_BACKEND"]` — `db`(기본) 또는 `cache`(분 창 요청 수 규칙만 `KitCache`
    로 센다). 모르는 값은 `kit_usage.E002` 가 기동 때 잡고, 그래도 오면 DB(정본 쪽)로 읽는다."""
    value = usage_settings().get("REQUESTS_BACKEND", BACKEND_DB)
    return BACKEND_CACHE if value == BACKEND_CACHE else BACKEND_DB
