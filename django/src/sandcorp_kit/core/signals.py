"""코어 신호.

`kit_error_answered` — 키트 미들웨어가 `KitError` 를 오류 형식 응답으로 바꿀 때 보낸다.
인자: `request`(HttpRequest), `error`(KitError). 감사 모듈이 `security` 오류를 보안 기록에 남긴다.
"""

from django.dispatch import Signal

kit_error_answered = Signal()
