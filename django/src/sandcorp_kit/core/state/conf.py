"""상태 백엔드 설정 읽기 — Django 설정 이름은 `KIT_STATE_*` 다.

    KIT_STATE_BACKEND = "db"                  # 기본 | "redis" | "memory"
    KIT_STATE_BACKENDS = {"cache": "redis"}   # 선택: 포트별 부분 덮어쓰기(refresh·lock·cache)
    KIT_STATE_REDIS_URL = "redis://…"         # redis 를 고른 포트가 있을 때만
    KIT_STATE_REDIS_PREFIX = "kit"            # 선택: redis 키 접두

Django `CACHES` 는 따르지 않는다 — 키트 설정만 본다. 시험이 `override_settings` 로 바꿀 수 있게
부를 때마다 읽는다.
"""

from __future__ import annotations

from collections.abc import Mapping

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

PORTS = ("refresh", "lock", "cache")
BACKENDS = ("db", "redis", "memory")
DEFAULT_BACKEND = "db"


def default_backend() -> object:
    return getattr(settings, "KIT_STATE_BACKEND", DEFAULT_BACKEND)


def overrides() -> object:
    return getattr(settings, "KIT_STATE_BACKENDS", {})


def redis_url() -> str:
    value = getattr(settings, "KIT_STATE_REDIS_URL", "")
    return value if isinstance(value, str) else ""


def redis_namespace() -> str:
    """redis 키 접두(기본 `kit`). 다른 앱과 Redis 를 나눌 때 바꾼다."""
    value = getattr(settings, "KIT_STATE_REDIS_PREFIX", "kit")
    return value if isinstance(value, str) and value else "kit"


def problems() -> list[tuple[str, str]]:
    """설정 오류 `(id, 메시지)` 목록 — 시스템 점검이 Error 로 올린다."""
    found: list[tuple[str, str]] = []
    base = default_backend()
    if not isinstance(base, str) or base not in BACKENDS:
        found.append(
            ("kit_core.E201", f"KIT_STATE_BACKEND 는 {'·'.join(BACKENDS)} 중 하나: {base!r}")
        )
    extra = overrides()
    if not isinstance(extra, Mapping):
        found.append(("kit_core.E202", "KIT_STATE_BACKENDS 는 {포트: 백엔드} dict 여야 한다"))
    else:
        for port, name in extra.items():
            if port not in PORTS:
                found.append(
                    (
                        "kit_core.E202",
                        f"KIT_STATE_BACKENDS 의 포트 {port!r} 를 모른다({'·'.join(PORTS)})",
                    )
                )
            elif not isinstance(name, str) or name not in BACKENDS:
                found.append(
                    (
                        "kit_core.E202",
                        f"KIT_STATE_BACKENDS[{port!r}] 는 {'·'.join(BACKENDS)} 중 하나: {name!r}",
                    )
                )
    return found


def backend_for(port: str) -> str:
    """그 포트가 쓰는 백엔드 이름. 설정이 잘못됐으면 `ImproperlyConfigured`."""
    if problems():
        raise ImproperlyConfigured("; ".join(message for _, message in problems()))
    extra = overrides()
    if isinstance(extra, Mapping) and port in extra:
        return str(extra[port])
    return str(default_backend())


def resolved() -> dict[str, str]:
    return {port: backend_for(port) for port in PORTS}
