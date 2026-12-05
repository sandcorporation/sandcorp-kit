"""문의함 사건 이름(spec/events.md 「문의함 사건」) — payload 는 문의 id 뿐이다.

이름·연락처·본문은 봉투에 싣지 않는다. 원문이 필요한 구독자는 `privacy.reveal`(스코프 + 사유,
접속기록 `reveal`)을 지난다.
"""

from sandcorp_kit.core.events import declare_event

RECEIVED = declare_event("inquiry.inquiry.received")
ANSWERED = declare_event("inquiry.inquiry.answered")
CLOSED = declare_event("inquiry.inquiry.closed")
