"""동기 신호 — `usage.limit.warned`(spec/modules/usage.md 「경보」)."""

from django.dispatch import Signal

# soft 규칙이 한도를 넘는 순간, 창마다 한 번. 인자: `tenant_id`·`rule`(규칙 key)·`scope_key`·
# `window`(창 이름)·`window_key`. 알림 채널을 새로 만들지 않는다 — 받아서 보내는 것은 구독이 한다.
limit_warned = Signal()
