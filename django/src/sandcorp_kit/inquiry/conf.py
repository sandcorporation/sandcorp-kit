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


REPLY_KEY_MAX = 100  # 호출자 멱등 키의 최대 길이


def reply_template() -> str:
    """답장 메일 템플릿 키(`INQUIRY["REPLY_TEMPLATE"]`). 없으면 빈 글자."""
    return str(section().get("REPLY_TEMPLATE", ""))


def notify_section() -> Mapping[str, object]:
    value = section().get("NOTIFY", {})
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def notify_template() -> str:
    """접수 알림 템플릿 키(`NOTIFY["TEMPLATE"]`). 없으면 빈 글자 — 알림을 보내지 않는다."""
    return str(notify_section().get("TEMPLATE", ""))


def notify_to() -> tuple[str, ...]:
    """접수 알림을 받는 직원(`INQUIRY["NOTIFY"]["TO"]`)."""
    value = notify_section().get("TO", ())
    return tuple(str(v) for v in cast(list[object] | tuple[object, ...], value))


def notify_admin_url() -> str:
    """알림에 싣는 관리 화면 주소 틀(`NOTIFY["ADMIN_URL"]`, `{id}` 자리). 없으면 빈 글자."""
    return str(notify_section().get("ADMIN_URL", ""))
