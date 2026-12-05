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
