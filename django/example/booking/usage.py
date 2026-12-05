"""데모 사용량 규칙 선언(앱 적재 때 `kit_usage` 가 읽는다) — spec/modules/usage.md 「한도 규칙」."""

from sandcorp_kit.usage.rules import declare

# 채팅 앞문(경로 표 `/api/chat` → `chat.edge`, `UsageGuardMiddleware` 가 센다): 방문자(헤더
# `X-Visitor-Id`)당 분당 3번, 테넌트당 분당 10번, IP 당 분당 60번 — 넘으면 429 + `Retry-After`.
declare(
    "chat.visitor.minute",
    limit=3,
    scope="key:visitor",
    window="minute",
    entry="http",
    call_types=["chat.edge"],
)
declare("chat.tenant.minute", limit=10, window="minute", entry="http", call_types=["chat.edge"])
declare(
    "chat.ip.minute",
    limit=60,
    scope="key:ip",
    window="minute",
    entry="http",
    call_types=["chat.edge"],
)
# 채팅 경로(`@usage_limited("chat")`)는 권한 검사 뒤 테넌트당 하루 20번까지 — HTTP 입구가 센다.
declare("chat.tenant.day", limit=20, entry="http", call_types=["chat"])
# 앱이 부른 LLM 호출(`usage.record`·`usage.check`)은 테넌트당 하루 200번까지 — 호출 입구가 센다.
declare("llm.tenant.day", limit=200, entry="call", call_types=["chat", "summary.*"])
