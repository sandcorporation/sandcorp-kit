"""로그아웃할 때 로그인 제공자의 세션도 끝내는 주소(OIDC RP-Initiated Logout 1.0,
spec/modules/auth.md 「로그아웃과 제공자 세션」).

설정 OIDC 제공자에 `post_logout_redirect_uri` 를 적은 제공자만 켜진다. 앱 로그아웃(세션 지우기)이
먼저 끝난 뒤 이 모듈이 발견 문서의 `end_session_endpoint` 에 `id_token_hint`(있을 때)·`client_id`·
`post_logout_redirect_uri` 를 붙인 주소를 만든다. 주소를 못 만들면 `None` — 어떤 실패도 로그아웃을
막지 않는다.

ID 토큰과 만든 주소는 비밀이다: 로그·감사·오류 글에 싣지 않고, 실패는 예외 클래스 이름만 남긴다.
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass

from sandcorp_kit.auth.conf import auth_settings
from sandcorp_kit.auth.discovery import discover
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.core.outbound import OutboundRefused, parse
from sandcorp_kit.core.outbound.address import allow_list

logger = logging.getLogger(__name__)

SOCIAL_PREFIX = "social:"


def usable_https(value: object) -> bool:
    """절대 https 주소인가 — `OUTBOUND.ALLOW` 가 그 출처를 열어 둔 개발 환경만 http 도 된다
    (발견 문서 끝점 검사와 같은 규칙). 공백·제어 문자가 든 값과 문자열이 아닌 값은 아니다."""
    if not isinstance(value, str) or not value:
        return False
    if any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        found = parse(value)
        return found.scheme == "https" or found.origin in allow_list()
    except (OutboundRefused, ValueError, TypeError):
        return False


def post_logout_uri(config: Mapping[str, object]) -> str:
    """제공자 설정의 `post_logout_redirect_uri` — 쓸 수 있으면 글자 그대로(다듬지 않는다),
    안 적었거나 쓸 수 없으면 빈 문자열(= 이 제공자는 켜지지 않았다).
    모양 오류는 시작 점검(E010)이 따로 낸다."""
    value = config.get("post_logout_redirect_uri")
    return value if isinstance(value, str) and usable_https(value) else ""


@dataclass(frozen=True, slots=True)
class Enabled:
    """로그아웃이 켜진 제공자 — 설정에서 읽은 값만(비밀 없음)."""

    name: str
    issuer: str
    client_id: str
    redirect_uri: str


def enabled_providers() -> dict[str, Enabled]:
    providers = auth_settings().providers
    found: dict[str, Enabled] = {}
    if not isinstance(providers, Mapping):
        return found
    for name, config in providers.items():
        if not isinstance(config, Mapping) or config.get("type") != "oidc":
            continue
        issuer, client_id = config.get("issuer"), config.get("client_id")
        redirect = post_logout_uri(config)
        if redirect and isinstance(issuer, str) and issuer and isinstance(client_id, str):
            found[str(name)] = Enabled(str(name), issuer, client_id, redirect)
    return found


def provider_logout_url(user_pk: int | str | None, method: str, id_token: str) -> str | None:
    """제공자 로그아웃 주소 또는 `None`. 절대 예외를 내지 않는다(앱 로그아웃은 이미 끝났다).

    `method` 는 로그인 때 세션에 둔 표시(`social:<제공자>`·`password`, 없으면 빈 문자열). 표시가
    `social:<제공자>` 면 그 제공자, 표시가 없는 옛 세션이면 그 사람에게 이어진 제공자 가운데
    켜진 것이 딱 하나일 때만 그 제공자. 비밀번호 로그인은 늘 `None`."""
    try:
        return _build(user_pk, method, id_token)
    except Exception as error:  # 발견 실패·설정 오류·그 밖 — 값·주소를 싣지 않고 이름만 남긴다
        logger.warning("제공자 로그아웃 주소를 만들지 못했다: %s", type(error).__name__)
        return None


def _build(user_pk: int | str | None, method: str, id_token: str) -> str | None:
    enabled = enabled_providers()
    if not enabled:
        return None
    if method.startswith(SOCIAL_PREFIX):
        target = enabled.get(method.removeprefix(SOCIAL_PREFIX))
    elif method == "" and user_pk is not None:
        linked = set(
            ExternalIdentity.objects.filter(
                user_id=user_pk, provider__in=list(enabled)
            ).values_list("provider", flat=True)
        )
        target = enabled[next(iter(linked))] if len(linked) == 1 else None
    else:
        target = None
    if target is None:
        return None
    endpoint = discover(target.issuer).end_session_endpoint
    if not endpoint:
        return None
    return compose(endpoint, target, id_token if method.startswith(SOCIAL_PREFIX) else "")


def compose(endpoint: str, target: Enabled, id_token: str) -> str:
    """끝점 주소에 질의를 덧붙인다 — 주소에 이미 있는 질의는 그대로 앞에 둔다."""
    pairs = [("id_token_hint", id_token)] if id_token else []
    pairs += [("client_id", target.client_id), ("post_logout_redirect_uri", target.redirect_uri)]
    added = urllib.parse.urlencode(pairs, quote_via=urllib.parse.quote)
    parts = urllib.parse.urlsplit(endpoint)
    query = f"{parts.query}&{added}" if parts.query else added
    return urllib.parse.urlunsplit(parts._replace(query=query))
