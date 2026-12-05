"""데모 사용량 규칙 선언(앱 적재 때 `kit_usage` 가 읽는다) — spec/modules/usage.md 「한도 규칙」."""

from sandcorp_kit.usage.rules import declare

# 채팅 경로(`@usage_limited("chat")`)는 테넌트당 하루 20번까지 — HTTP 입구가 센다.
declare("chat.tenant.day", limit=20, entry="http", call_types=["chat"])
# 앱이 부른 LLM 호출(`usage.record`·`usage.check`)은 테넌트당 하루 200번까지 — 호출 입구가 센다.
declare("llm.tenant.day", limit=200, entry="call", call_types=["chat", "summary.*"])
