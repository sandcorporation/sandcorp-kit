"""`SANDCORP_KIT["MAILBOX"]` 읽기(spec/modules/mailbox.md 「이름 모음」). 부를 때마다 읽는다."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import cast

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import KitConfigError

DEFAULT_STATE_TTL = 10 * 60
DEFAULT_GAP_DAYS = 7
_SPAN = re.compile(r"^(\d+)\s*([smhd])$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def section() -> Mapping[str, object]:
    value = kit_settings().get("MAILBOX", {})
    if not isinstance(value, Mapping):
        raise KitConfigError("SANDCORP_KIT['MAILBOX'] 는 dict 여야 한다")
    return cast(Mapping[str, object], value)


def _required(name: str) -> str:
    value = section().get(name)
    if not isinstance(value, str) or not value:
        raise KitConfigError(f"SANDCORP_KIT['MAILBOX']['{name}'] 가 필요하다")
    return value


def redirect_uri() -> str:
    """공급자 앱에 등록한 콜백 주소(`/kit/mailbox/oauth/callback/` 의 전체 주소)."""
    return _required("REDIRECT_URI")


def return_url() -> str:
    """연결이 끝난 뒤 브라우저를 보낼 앱 화면 주소(`?mailbox=…` 가 붙는다)."""
    return _required("RETURN_URL")


def state_ttl() -> int:
    """state 유효 시간(초). 정수 초 또는 `"10m"`·`"600s"`·`"1h"` 꼴(기본 10분)."""
    raw = section().get("STATE_TTL", DEFAULT_STATE_TTL)
    if isinstance(raw, bool):
        raise KitConfigError("SANDCORP_KIT['MAILBOX']['STATE_TTL'] 는 시간이어야 한다")
    if isinstance(raw, int) and raw > 0:
        return raw
    found = _SPAN.match(str(raw).strip().lower()) if isinstance(raw, str) else None
    if found is None or int(found[1]) <= 0:
        raise KitConfigError(f"SANDCORP_KIT['MAILBOX']['STATE_TTL'] 는 `600`·`10m` 꼴: {raw!r}")
    return int(found[1]) * _UNIT_SECONDS[found[2]]


def gap_days() -> int:
    """delta 시작점이 만료됐을 때 거꾸로 메우는 날 수(기본 7)."""
    raw = section().get("GAP_DAYS", DEFAULT_GAP_DAYS)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise KitConfigError(f"SANDCORP_KIT['MAILBOX']['GAP_DAYS'] 는 양의 정수여야 한다: {raw!r}")
    return raw
