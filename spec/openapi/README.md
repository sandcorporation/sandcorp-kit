# HTTP 규약

목록 쿼리·오류·AI 승인·엑셀 가져오기의 OpenAPI 문서.

| 파일 | 내용 |
|---|---|
| [`core.yaml`](core.yaml) | 오류 형식, 목록 쿼리 인자·응답(데모 `GET /api/bookings` 를 예로) |
| [`audit.yaml`](audit.yaml) | 객체 이력 타임라인 `GET /kit/audit/{type}/{id}/`, 데모 예약 고치기 `PATCH /api/bookings/{id}` |
| [`perm.yaml`](perm.yaml) | 역할 목록·복제·고치기, 멤버 역할 배정·해제, 멤버십 비활성 `/kit/perm/…` |
| [`auth.yaml`](auth.yaml) | 세션 로그인·소셜·보호 자원 메타데이터, 인가 서버 `/oauth/…` |
| [`mcp.yaml`](mcp.yaml) | MCP Streamable HTTP `/mcp`(POST 한 메시지·배치, GET·DELETE 405) |
| [`ai.yaml`](ai.yaml) | AI 실행·한도·승인 큐(제안 결정)·자동화 규칙·연결 목록 `/kit/ai/…` |
| [`sheets.yaml`](sheets.yaml) | 엑셀 가져오기 올리기·작업·확정·오류 파일 `/kit/sheets/…` |
| [`notify.yaml`](notify.yaml) | Solapi 결과 웹훅 `/kit/notify/webhooks/solapi/{endpoint_id}/` |
| [`storage.yaml`](storage.yaml) | 파일 저장소 올리기·완료·내려받기·서명 끝점 `/kit/storage/…` |
| [`payments.yaml`](payments.yaml) | 결제 시작·승인·수동 승인·조회·PG 웹훅 `/kit/payments/…` |
| [`privacy.yaml`](privacy.yaml) | 접속기록 목록·점검 보고서 `/kit/privacy/…`, 데모 수강생 원문 열람 `GET /api/students/{id}` |
| [`documents.yaml`](documents.yaml) | 문서 PDF 발행·목록·상세·내려받기·다시 그리기·무효, 전자서명 요청·서명자 길 `/kit/documents/…` |
| [`commerce.yaml`](commerce.yaml) | 상품·옵션·SKU 만들기·보관·켜고 끄기, 상품 목록 `/kit/commerce/…` |
| [`usage.yaml`](usage.yaml) | 사용량 집계 `GET /kit/usage/summary`, 한도 값 목록·쓰기 `/kit/usage/limits…` |
| [`inquiry.yaml`](inquiry.yaml) | 문의 접수 `POST /kit/inquiry/submit/`(익명·세션 CSRF)·관리 목록 `GET /kit/inquiry/`(마스킹) |
| [`mailbox.yaml`](mailbox.yaml) | 메일함 연결 시작 `POST /kit/mailbox/connect/`(`mailbox.manage`·세션 CSRF)·공급자 콜백 `GET /kit/mailbox/oauth/callback/`(302) |
| [`slack.yaml`](slack.yaml) | Slack 설치·연결 끊기·채널 목록·단추 받기 `POST /kit/slack/interactivity/`·이벤트 받기 `POST /kit/slack/events/`(서명이 인증) |
