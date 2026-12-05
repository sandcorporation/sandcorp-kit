"""`SANDCORP_KIT["INQUIRY"]` 읽기(spec/modules/inquiry.md 「설정」) — 부를 때마다 읽는다."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from sandcorp_kit.core.conf import kit_settings

DEFAULT_KINDS = ("general",)
DEFAULT_BODY_MAX = 4000


def section() -> Mapping[str, object]:
    return cast(Mapping[str, object], kit_settings().get("INQUIRY", {}))


def kinds() -> tuple[str, ...]:
    """접수할 수 있는 종류. 선언이 없으면 `general` 하나."""
    value = section().get("KINDS")
    return DEFAULT_KINDS if not value else tuple(cast(list[str] | tuple[str, ...], value))


def body_max() -> int:
    return int(cast(int, section().get("BODY_MAX", DEFAULT_BODY_MAX)))


DEFAULT_HONEYPOT = "website"
DEFAULT_WINDOW = 900
DEFAULT_MAX = 5


def honeypot_field() -> str:
    """honeypot 입력 이름(기본 `website`)."""
    return str(section().get("HONEYPOT_FIELD", DEFAULT_HONEYPOT))


def limit_section() -> Mapping[str, object]:
    value = section().get("LIMIT", {})
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def limit_window() -> int:
    """IP 제한 창(초, 기본 900 = 15분)."""
    return int(cast(int, limit_section().get("WINDOW", DEFAULT_WINDOW)))


def limit_max() -> int:
    """창 안에 한 IP 가 시도할 수 있는 횟수(기본 5)."""
    return int(cast(int, limit_section().get("MAX", DEFAULT_MAX)))


def allow_atomic() -> bool:
    """바깥 `atomic` 안의 접수를 허용(시험 설정만 — 운영에서 켜면 `kit_inquiry.E003`)."""
    return bool(limit_section().get("ALLOW_ATOMIC", False))
