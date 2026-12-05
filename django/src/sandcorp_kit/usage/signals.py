"""동기 신호 — `usage.limit.warned`·`usage.limit.changed`·`usage.reservation.expired`
(spec/modules/usage.md, spec/events.md)."""

from django.dispatch import Signal

# soft 규칙이 한도를 넘는 순간, 창마다 한 번. 인자: `tenant_id`·`rule`(규칙 key)·`scope_key`·
# `window`(창 이름)·`window_key`. 알림 채널을 새로 만들지 않는다 — 받아서 보내는 것은 구독이 한다.
limit_warned = Signal()

# 테넌트별 한도 값이 바뀌었다(`set_limit`) — 바꾼 트랜잭션 안. 인자: `tenant_id`·`rule`(규칙 key)·
# `before`·`after`(`{limit, mode, enabled}`)·`version`·`by`(바꾼 주체 `sub`). 받는 쪽이 실패하면
# 값도 롤백된다(감사 한 행과 같은 트랜잭션).
limit_changed = Signal()

# 열린 채 시한(`expires_at`)이 지난 예약을 `expire` 가 예약액으로 확정했다 — 확정한 트랜잭션
# 안(예약 행을 먼저 닫은 뒤라 정산과 겹치지 않는다). 인자: `tenant_id`·`reservation`(예약 id)·
# `call_type`·`model`·`subject`·`amounts`(`{requests, tokens, cost_usd}`). ai 가 받아 `AiRun` 을
# `error` 로 닫는다 — 받는 쪽이 실패하면 이 예약의 확정도 롤백되고 다음 `expire` 가 다시 한다.
reservation_expired = Signal()
