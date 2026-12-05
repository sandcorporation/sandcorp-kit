"""동기 신호 — `usage.limit.warned`·`usage.limit.changed`(spec/modules/usage.md, spec/events.md)."""

from django.dispatch import Signal

# soft 규칙이 한도를 넘는 순간, 창마다 한 번. 인자: `tenant_id`·`rule`(규칙 key)·`scope_key`·
# `window`(창 이름)·`window_key`. 알림 채널을 새로 만들지 않는다 — 받아서 보내는 것은 구독이 한다.
limit_warned = Signal()

# 테넌트별 한도 값이 바뀌었다(`set_limit`) — 바꾼 트랜잭션 안. 인자: `tenant_id`·`rule`(규칙 key)·
# `before`·`after`(`{limit, mode, enabled}`)·`version`·`by`(바꾼 주체 `sub`). 받는 쪽이 실패하면
# 값도 롤백된다(감사 한 행과 같은 트랜잭션).
limit_changed = Signal()
