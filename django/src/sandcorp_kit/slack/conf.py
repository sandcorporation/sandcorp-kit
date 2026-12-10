"""`SANDCORP_KIT["SLACK"]` 읽기(spec/modules/slack.md 「설정」) — 부를 때마다 읽는다."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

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
