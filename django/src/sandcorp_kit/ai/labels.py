"""자동화 화면의 사람 읽는 이름 — 코드 이름(트리거·용도·동작·채널·상태) → 표시 이름.

앱 설정 `SANDCORP_KIT["AI"]["LABELS"]` 가 먼저, 없으면 키트가 아는 이름, 그래도 없으면 코드 그대로.
UI 는 이 이름만 그리고 코드는 툴팁으로 둔다(spec/modules/ai.md 「표시 이름」).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from sandcorp_kit.ai.budget import ai_settings

# 키트가 이름을 정하는 것: 연결 종류·채널·상태·시험용 제공자.
KIT_LABELS: Mapping[str, str] = {
    "kind:mcp": "외부 AI 도구",
    "kind:notify": "알림",
    "kind:ai": "AI",
    "channel:alimtalk": "카카오 알림톡",
    "channel:sms": "문자(SMS)",
    "channel:lms": "문자(LMS)",
    "channel:email": "이메일",
    "channel:fake": "시험용 발송",
    "provider:fake": "시험용 AI",
    "provider:anthropic": "Anthropic",
    "provider:openai": "OpenAI",
    "status:configured": "연결됨",
    "status:active": "사용 중",
    "status:disabled": "꺼짐",
    "status:fake": "시험 연결",
}


def label(name: str, prefix: str = "") -> str:
    """`LABELS[name]` → 키트 이름(`<prefix>:<name>`) → `name`."""
    own = cast(Mapping[str, str], ai_settings().get("LABELS", {}))
    if name in own:
        return own[name]
    return KIT_LABELS.get(f"{prefix}:{name}" if prefix else name, name)
