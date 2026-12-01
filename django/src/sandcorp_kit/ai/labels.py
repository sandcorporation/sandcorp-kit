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


def ro(word: str) -> str | None:
    """조사 「로/으로」를 받침으로 고른다. 괄호로 끝나면 괄호 앞 글자로 본다.

    받침 없음·ㄹ받침 → 「로」, 그 밖의 받침 → 「으로」. 끝 글자가 한글이 아니면(영문·숫자) 읽는 법을
    모르므로 `None` — 부르는 쪽은 조사 없는 꼴을 쓴다.
    """
    text = word.rstrip()
    while text.endswith(")") and "(" in text:
        text = text[: text.rindex("(")].rstrip()
    if not text:
        return None
    code = ord(text[-1]) - 0xAC00
    if not 0 <= code < 11172:
        return None
    final = code % 28
    return "로" if final in (0, 8) else "으로"
