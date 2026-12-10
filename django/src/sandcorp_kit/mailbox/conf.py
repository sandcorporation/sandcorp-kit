"""`SANDCORP_KIT["MAILBOX"]` 읽기(spec/modules/mailbox.md 「이름 모음」). 부를 때마다 읽는다."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import cast
from urllib.parse import urlsplit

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


# 공급자 주소 이름 다섯 — `ENDPOINTS` 의 키이고 값의 기본은 실제 공급자 주소다(providers.py).
ENDPOINT_NAMES = ("google_authorize", "google_oauth", "gmail", "ms_login", "graph")


def endpoint_overrides() -> dict[str, str]:
    """`MAILBOX["ENDPOINTS"]` — 검토 환경이 공급자 주소를 가짜 서버로 돌리는 설정(없으면 빈 dict).

    키는 `ENDPOINT_NAMES` 만, 값은 `http(s)://호스트[:포트][/경로]`(질의·조각 없음)."""
    raw = section().get("ENDPOINTS")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise KitConfigError("SANDCORP_KIT['MAILBOX']['ENDPOINTS'] 는 dict 여야 한다")
    found: dict[str, str] = {}
    for name, value in raw.items():
        if name not in ENDPOINT_NAMES:
            raise KitConfigError(
                f"SANDCORP_KIT['MAILBOX']['ENDPOINTS'] 의 키 {name!r} 를 모른다 — "
                f"{', '.join(ENDPOINT_NAMES)} 만"
            )
        parts = urlsplit(value) if isinstance(value, str) else None
        if (
            parts is None
            or parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.query
            or parts.fragment
        ):
            raise KitConfigError(
                f"SANDCORP_KIT['MAILBOX']['ENDPOINTS']['{name}'] 는 "
                "http(s)://호스트[:포트][/경로] 꼴이어야 한다"
            )
        found[str(name)] = cast(str, value).rstrip("/")
    return found


def fake_allowed() -> bool:
    """검토 환경 도구(가짜 서버·`ENDPOINTS`)를 써도 되는 프로세스인가 — `DEBUG`·`DEMO_MODE`·
    `ALLOW_FAKE`(시험은 `TESTING`)중 하나가 켜져 있다."""
    from django.conf import settings

    kit = kit_settings()
    return bool(
        getattr(settings, "DEBUG", False)
        or kit.get("DEMO_MODE")
        or kit.get("ALLOW_FAKE")
        or kit.get("TESTING")
    )


def differs_from_default(name: str, url: str, default: str) -> bool:
    """`ENDPOINTS` 의 값이 기본 주소와 다른가(끝 `/` 는 무시) — `endpoint()` 와 `E003` 이 같이 쓰는
    규칙 하나. 기본값과 같으면 바꾼 것이 아니다."""
    return url.rstrip("/") != default.rstrip("/")


def endpoint(name: str, default: str) -> str:
    """공급자 주소 하나 — `ENDPOINTS` 가 기본값과 다르게 바꿨으면 그것(운영에서는 거부 — `E003` 과
    같은 규칙), 아니면 `default`."""
    changed = endpoint_overrides().get(name)
    if changed is None or not differs_from_default(name, changed, default):
        return default
    if not fake_allowed():
        raise KitConfigError(
            "SANDCORP_KIT['MAILBOX']['ENDPOINTS'] 는 DEBUG·DEMO_MODE·ALLOW_FAKE 가 켜진 "
            "검토 환경에서만 쓴다"
        )
    return changed
