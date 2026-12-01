"""알림 이벤트(spec/events.md). 동기 신호 — 상태를 바꾼 트랜잭션 안에서 보낸다.

- `message_sent` (`notify.message.sent`): 대행사·메일 서버가 받았다. 인자 `message`.
- `message_delivered` (`notify.message.delivered`): 대행사 조회로 최종 전달 확인. 인자 `message`.
- `message_failed` (`notify.message.failed`): 최종 실패. 인자 `message`, `error`.
"""

from django.dispatch import Signal

message_sent = Signal()
message_failed = Signal()
message_delivered = Signal()
