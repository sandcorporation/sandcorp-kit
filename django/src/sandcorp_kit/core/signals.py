"""코어 신호.

`kit_error_answered` — 키트 미들웨어가 `KitError` 를 오류 형식 응답으로 바꿀 때 보낸다.
인자: `request`(HttpRequest), `error`(KitError). 감사 모듈이 `security` 오류를 보안 기록에 남긴다.

`kit_ops_alert` — 운영 알림. 공개 경계가 설정 오류를 정제해 답할 때 보낸다.
인자: `boundary`(`http`·`cli`·`worker <source>`·…), `error`(원래 예외 — 클래스·메시지는 여기와
운영 로그에만. 워커 재시도 소진은 남은 오류 글).

`kit_worker_denied` — Outbox 처리기·작업 본문이 `NotPermitted` 로 끝났다(워커 결과 표).
인자: `error`(KitError), `source`(`outbox:<topic>`·`job:<key>`). 감사 모듈이 보안 기록에 남긴다.

`kit_ops_setting_changed` — 운영 설정 값이 바뀌었다(`core.ops_setting.changed`).
쓰기 트랜잭션 안에서 보낸다.
인자: `tenant_id`(None 이면 전역), `changes`({이름: (before, after)}), `via`.
"""

from django.dispatch import Signal

kit_error_answered = Signal()
kit_ops_alert = Signal()
kit_worker_denied = Signal()
kit_ops_setting_changed = Signal()
