"""캐시 길 — `USAGE["REQUESTS_BACKEND"] = "cache"` 의 분 창 요청 수 규칙(spec/modules/usage.md
「고빈도 요청 제한 길」).

`KitCache.incr(key, ttl)` 가 고정 창을 원자적으로 센다(키가 새로 생길 때만 TTL — 창 길이 + 여유).
키 = `usage:<테넌트>:<규칙 key>:<scope_key>:<창 키>`.

- **거절된 시도도 센다** — 고정 창 카운터의 성질이다(DB 길은 롤백으로 세지 않는다).
- **캐시 오류 때 DB 로 대신 세지 않는다**(정본이 둘이 되는 것을 막는다): hard 규칙은 닫힌 쪽으로
  실패 — `UsageUnavailable`(503, `Retry-After: 1`)이고 운영 로그를 남긴다. soft 규칙은 통과한다
  (경보만 건너뛴다). 호출한 쪽이 DB 카운터를 이미 올렸다면 그 `atomic` 이 롤백된다.
- **soft 는 늘 통과한다**(429 없음). 넘으면 경보를 창마다 한 번만 낸다 — 그 한 번은
  `KitCache.add("usage:warned:<키>")` 가 참일 때 얻는다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.state import kit_cache
from sandcorp_kit.usage.errors import UsageUnavailable
from sandcorp_kit.usage.rules import Rule
from sandcorp_kit.usage.signals import limit_warned
from sandcorp_kit.usage.windows import Window, cache_ttl

ops_log = logging.getLogger("sandcorp_kit.ops")
log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Hit:
    """한 호출이 닿는 카운터 하나 — 규칙·범위 키·창·그때 읽은 한도."""

    rule: Rule
    scope_key: str
    window: Window
    limit: int
    cached: bool

    @property
    def soft(self) -> bool:
        return self.rule.mode == "soft"


def cache_key(hit: Hit) -> str:
    tenant = current_tenant().pk
    return f"usage:{tenant}:{hit.rule.key}:{hit.scope_key}:{hit.window.key}"


def warn(hit: Hit) -> None:
    """soft 경보 — 운영 로그 + 신호. 받는 쪽의 오류가 호출을 막지 않는다."""
    tenant = current_tenant().pk
    ops_log.warning(
        "사용량 한도 경보 rule=%s scope=%s window=%s", hit.rule.key, hit.scope_key, hit.window.key
    )
    for receiver, outcome in limit_warned.send_robust(
        Rule,
        tenant_id=tenant,
        rule=hit.rule.key,
        scope_key=hit.scope_key,
        window=hit.window.name,
        window_key=hit.window.key,
    ):
        if isinstance(outcome, Exception):
            log.error("usage.limit.warned 수신자 %r 가 실패했다", receiver, exc_info=outcome)


def _fail(hit: Hit, error: Exception) -> None:
    """캐시 오류 — hard 는 닫힘, soft 는 통과(경보만 건너뜀)."""
    ops_log.error("사용량 캐시 길 오류 rule=%s: %s", hit.rule.key, error)
    if not hit.soft:
        raise UsageUnavailable("사용량 카운터를 잠시 쓸 수 없다") from error


def _warn_once(hit: Hit, key: str) -> None:
    try:
        first = kit_cache().add(f"usage:warned:{key}", "1", ttl=cache_ttl(hit.window))
    except Exception as error:
        ops_log.error("사용량 경보 표지를 못 남겼다 rule=%s: %s", hit.rule.key, error)
        return
    if first:
        warn(hit)


def count(hit: Hit, amount: int = 1, *, undo: bool = False) -> bool:
    """`amount`(기본 1)를 한 번에 올린다. hard 규칙이 한도를 넘으면 `False`. 기본은 올린 값이 남는다
    (거절된 시도도 센다 — 요청 한 건씩 오는 HTTP 입구). `undo=True`(`reserve`)는 넘으면 올린 만큼을
    되돌리고 거절한다 — 큰 양의 거절이 창을 막아 두지 않게. soft 는 늘 `True`.
    캐시 오류는 위 규약."""
    key = cache_key(hit)
    ttl = cache_ttl(hit.window)
    try:
        used = kit_cache().incr(key, ttl=ttl, by=amount)
    except Exception as error:
        _fail(hit, error)
        return True
    if used <= hit.limit:
        return True
    if hit.soft:
        _warn_once(hit, key)
        return True
    if undo:
        try:
            kit_cache().incr(key, ttl=ttl, by=-amount)
        except Exception as error:
            ops_log.error("사용량 캐시 길 되돌림 실패 rule=%s: %s", hit.rule.key, error)
    return False


def observed(hit: Hit, amount: int = 1) -> None:
    """관측(`record`) — 올리기만 한다. 한도를 넘어도 막지 않고(soft 는 경보), 캐시 오류도 삼킨다."""
    key = cache_key(hit)
    try:
        used = kit_cache().incr(key, ttl=cache_ttl(hit.window), by=amount)
    except Exception as error:
        ops_log.error("사용량 캐시 길 오류 rule=%s: %s", hit.rule.key, error)
        return
    if hit.soft and used > hit.limit:
        _warn_once(hit, key)


def used(hit: Hit) -> int | None:
    """읽기만(`check`) — 지금 센 값. 오류면 hard 는 `UsageUnavailable`, soft 는 `None`(건너뜀)."""
    try:
        value = kit_cache().get(cache_key(hit))
    except Exception as error:
        _fail(hit, error)
        return None
    return int(value) if value else 0
