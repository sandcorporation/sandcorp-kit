"""코어 신호.

`kit_error_answered` — 키트 미들웨어가 `KitError` 를 오류 형식 응답으로 바꿀 때 보낸다.
인자: `request`(HttpRequest), `error`(KitError). 감사 모듈이 `security` 오류를 보안 기록에 남긴다.

`kit_ops_alert` — 운영 알림. 공개 경계가 설정 오류를 정제해 답할 때 보낸다.
인자: `boundary`(`http`·`cli`·…), `error`(원래 예외 — 클래스·메시지는 여기와 운영 로그에만).
"""

from django.dispatch import Signal

kit_error_answered = Signal()
kit_ops_alert = Signal()
