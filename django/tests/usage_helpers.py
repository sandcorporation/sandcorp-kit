"""시험 도우미 — 사용량(`kit_usage`) 규칙·주체·설정."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import NoReturn

from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage.rules import USAGE_RULES, Rule

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00
PRICES = {
    "fake:demo-small": {"input": "3", "output": "15", "cached": "0.3"},
}


def principal(tenant: Tenant) -> Principal:
    return Principal(iss="kit", sub="sys", kind="system", via="job", tenant_id=tenant.pk)


@contextmanager
def usage_rules(
    *rules: Rule, prices: Mapping[str, object] | None = None, config: Mapping[str, object] = {}
) -> Iterator[None]:
    """코드 규칙을 이 규칙들로 바꾸고(데모 선언은 빠진다) 설정 `USAGE` 를 시험 값으로 둔다."""
    usage: dict[str, object] = {"TZ": "Asia/Seoul", "PRICES": PRICES if prices is None else prices}
    usage.update(config)
    kit = {**settings.SANDCORP_KIT, "USAGE": usage}
    with (
        USAGE_RULES.override({rule.key: rule for rule in rules}, clear=True),
        override_settings(SANDCORP_KIT=kit),
    ):
        yield


class BrokenCache:
    """모든 호출이 실패하는 `KitCache`(Redis 가 끊긴 상황)."""

    def _down(self, *args: object, **kwargs: object) -> NoReturn:
        raise ConnectionError("cache down")

    get = set = add = delete = incr = incr_within = _down


@contextmanager
def shared_cache(*, broken: bool = False) -> Iterator[None]:
    """분 창 요청 수 규칙을 `KitCache`(프로세스 안 `memory`)로 센다 — `broken` 이면 캐시가 끊겼다.
    설정 `USAGE["REQUESTS_BACKEND"]="cache"` 는 `usage_rules(config=...)` 가 넣는다."""
    from unittest.mock import patch

    from sandcorp_kit.core import state

    with override_settings(KIT_STATE_BACKEND="memory"):
        state.reset()
        try:
            if broken:
                with patch("sandcorp_kit.usage.cachepath.kit_cache", lambda: BrokenCache()):
                    yield
            else:
                yield
        finally:
            state.reset()


CACHE = {"REQUESTS_BACKEND": "cache"}
