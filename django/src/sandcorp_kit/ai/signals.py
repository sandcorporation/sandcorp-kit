"""AI 이벤트(spec/events.md). 동기 신호 — 상태를 바꾼 트랜잭션 안에서 보낸다.

- `run_completed` (`ai.run.completed`): 호출 한 번이 끝났다
  (ok·refused·error·budget_exceeded). 인자 `run`.
"""

from django.dispatch import Signal

run_completed = Signal()
