"""`SANDCORP_KIT["SLACK"]` 읽기(spec/modules/slack.md 「설정」) — 부를 때마다 읽는다."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta
from typing import cast
from urllib.parse import urlsplit

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import KitConfigError

# Slack 서명 창 — 지금과 요청 시각이 이보다 벌어지면 낡은 요청이다.
SIGNATURE_WINDOW_SECONDS = 300


def slack_settings() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("SLACK", {}))


def signing_secret() -> str:
    """서명 검사 키. 없으면 설정 오류(요청이 서명 없이 통과하지 않는다)."""
    value = slack_settings().get("SIGNING_SECRET")
    if not isinstance(value, str) or not value:
        raise KitConfigError("SANDCORP_KIT['SLACK']['SIGNING_SECRET'] 이 없다")
    return value


DEFAULT_SCOPES = ("chat:write", "users:read", "users:read.email", "channels:read")
STATE_LIFETIME_SECONDS = 600


def _text(name: str) -> str:
    value = slack_settings().get(name)
    if not isinstance(value, str) or not value:
        raise KitConfigError(f"SANDCORP_KIT['SLACK']['{name}'] 이 없다")
    return value


def redirect_uri() -> str:
    """Slack 앱에 등록한 콜백 주소(`oauth.v2.access` 에도 같은 값을 보낸다)."""
    return _text("REDIRECT_URI")


def return_url() -> str:
    """설치가 끝나면 브라우저를 보낼 같은 사이트 경로."""
    value = slack_settings().get("RETURN_URL")
    return value if isinstance(value, str) and value else "/"


def scopes() -> tuple[str, ...]:
    value = slack_settings().get("SCOPES")
    if isinstance(value, (list, tuple)) and value:
        return tuple(str(item) for item in value)
    return DEFAULT_SCOPES


DEFAULT_STALE_AFTER = timedelta(hours=2)
_DURATION = re.compile(r"(\d+)([smhd])")
_UNIT = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


def _duration(name: str, value: object) -> timedelta:
    found = _DURATION.fullmatch(value) if isinstance(value, str) else None
    if found is None or int(found[1]) == 0:
        raise KitConfigError(f"SANDCORP_KIT['SLACK']['{name}'] 는 '2h'·'30m' 같은 글이다")
    return timedelta(**{_UNIT[found[2]]: int(found[1])})


def stale_after() -> timedelta:
    """카드가 이만큼 오래되면 단추 대신 「웹에서 여세요」 로 안내한다(`STALE_AFTER`, 기본 2h).

    `<정수><s|m|h|d>` 꼴. 틀린 값은 설정 오류 — 조용히 기본값으로 가지 않는다."""
    value = slack_settings().get("STALE_AFTER")
    return DEFAULT_STALE_AFTER if value is None else _duration("STALE_AFTER", value)


def card_expires_after() -> timedelta | None:
    """카드 알림이 이만큼 지나도록 못 올랐으면 버린다(`CARD_EXPIRES_AFTER`, 기본 없음 = 만료 없음).

    `STALE_AFTER` 와 같은 `<정수><s|m|h|d>` 꼴, 틀린 값은 설정 오류. `post_card(expires_after=)` 의
    건별 값이 이 기본값보다 앞선다."""
    value = slack_settings().get("CARD_EXPIRES_AFTER")
    return None if value is None else _duration("CARD_EXPIRES_AFTER", value)


# 사람용 글 열쇠(`SLACK["TEXTS"]`) — 이 밖의 열쇠는 시작 검사(`kit_slack.E004`)가 잡는다.
TEXT_KEYS = ("NO_ACCOUNT", "GUEST", "STALE", "FAILED", "DISCONNECTED")


def texts() -> Mapping[str, object]:
    """앱이 정한 사람용 글(`TEXTS`) — 없으면 빈 매핑(기본 글)."""
    value = slack_settings().get("TEXTS")
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def texts_problems() -> list[str]:
    """`TEXTS` 가 틀린 곳들(맞으면 빈 목록) — 매핑이 아님·모르는 열쇠·글이 아니거나 빈 값."""
    value = slack_settings().get("TEXTS")
    if value is None:
        return []
    if not isinstance(value, Mapping):
        return ["TEXTS 는 {열쇠: 글} 매핑이다"]
    found = [f"모르는 열쇠 {key!r}" for key in value if key not in TEXT_KEYS]
    found += [
        f"{key} 는 공백이 아닌 글이다"
        for key in TEXT_KEYS
        if key in value and (not isinstance(value[key], str) or not value[key].strip())
    ]
    return found


DEFAULT_API_BASE = "https://slack.com"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def api_base_problem(value: object) -> str | None:
    """계정 옵션 `API_BASE` 가 뿌리 주소가 아니면 이유 한 줄(맞으면 None).

    `https://` 만, 또는 호스트가 `localhost`·`127.0.0.1`·`::1` 일 때만 `http://`. 경로·질의·조각·
    사용자 정보·끝 `/` 는 받지 않는다 — 뿌리만."""
    if not isinstance(value, str) or not value:
        return "문자열 주소여야 한다"
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port  # noqa: B018 — 잘못된 포트는 여기서 ValueError
    except ValueError:
        return "주소를 읽을 수 없다"
    if parts.scheme not in ("https", "http") or not host:
        return "https://호스트 꼴이어야 한다"
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        return "http:// 는 localhost·127.0.0.1·::1 에서만 쓴다"
    if parts.path or parts.query or parts.fragment or parts.username or parts.password:
        return "뿌리(스킴·호스트·포트)만 쓴다 — 경로·질의·끝 / 는 받지 않는다"
    if value.endswith(("/", "?", "#")):
        return "뿌리(스킴·호스트·포트)만 쓴다 — 경로·질의·끝 / 는 받지 않는다"
    return None


def api_base(options: Mapping[str, object]) -> str:
    """http 어댑터 계정의 Slack API 뿌리 — 없으면 `https://slack.com`, 틀리면 설정 오류."""
    value = options.get("API_BASE")
    if value is None:
        return DEFAULT_API_BASE
    problem = api_base_problem(value)
    if problem:
        raise KitConfigError(f"slack.api 계정 OPTIONS['API_BASE'] 가 틀렸다: {problem}")
    return str(value)
