"""ai 가 선언하는 사용량 규칙(앱 적재 때 `kit_usage` 가 읽는다) — spec/modules/ai.md 「M17 합침」.

`ai.monthly.cost`: 테넌트당 한 달 USD 36(옛 기본 50,000원 ÷ 1,400 올림)까지, 막는 규칙(hard) —
`ai.*` 호출(`service.run` 의 `usage.reserve`)의 상한 비용을 예약하고 정산이 확정한다. 앱은
`USAGE["RULES"]`(같은 `key` 의 `limit` 덮어쓰기)·테넌트별 `UsageLimit`(`set_limit`)으로 값을 바꾼다.
한도는 마이크로달러(10⁻⁶ USD) 정수다.
"""

from sandcorp_kit.usage.rules import declare

MONTHLY_COST_RULE = "ai.monthly.cost"

declare(
    MONTHLY_COST_RULE,
    limit=36_000_000,
    measure="cost_usd",
    window="month",
    call_types=["ai.*"],
)
