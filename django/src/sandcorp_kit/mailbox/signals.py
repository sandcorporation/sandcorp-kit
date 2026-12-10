"""메일함 동기 신호(spec/modules/mailbox.md 「이름 모음」) — 상태를 바꾼 트랜잭션 안에서 보낸다.

- `connection_invalidated` (`mailbox.connection.invalidated`): 연결이 `needs_reconnect` 로 들어갔다.
  sender `MailConnection`, 인자 `connection`·`reason`(짧은 코드 — 토큰·공급자 오류 본문 없음).
"""

from django.dispatch import Signal

connection_invalidated = Signal()
