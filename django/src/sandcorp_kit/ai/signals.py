"""AI 이벤트(spec/events.md). 동기 신호 — 상태를 바꾼 트랜잭션 안에서 보낸다.

- `run_completed` (`ai.run.completed`): 호출 한 번이 끝났다
  (ok·refused·error·budget_exceeded). 인자 `run`.
- `proposal_created` (`ai.proposal.created`): 제안이 생겼다(pending). 인자 `proposal`.
- `proposal_decided` (`ai.proposal.decided`): 사람이 승인·반려했다. 인자 `proposal`.
- `proposal_executed` (`ai.proposal.executed`): 실행이 끝났다(executed·failed). 인자 `proposal`.
"""

from django.dispatch import Signal

run_completed = Signal()
proposal_created = Signal()
proposal_decided = Signal()
proposal_executed = Signal()
# `ai.rule.toggled`: 규칙의 enabled·mode 가 바뀌었다. 인자 `rule`, `by`(user_id). 바꾼 트랜잭션 안.
rule_toggled = Signal()
