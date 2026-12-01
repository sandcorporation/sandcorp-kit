# HTTP 규약

목록 쿼리·오류·AI 승인·엑셀 가져오기의 OpenAPI 문서.

| 파일 | 내용 |
|---|---|
| [`core.yaml`](core.yaml) | 오류 형식, 목록 쿼리 인자·응답(데모 `GET /api/bookings` 를 예로) |
| [`audit.yaml`](audit.yaml) | 객체 이력 타임라인 `GET /kit/audit/{type}/{id}/`, 데모 예약 고치기 `PATCH /api/bookings/{id}` |
| [`perm.yaml`](perm.yaml) | 역할 목록·복제·고치기, 멤버 역할 배정·해제, 멤버십 비활성 `/kit/perm/…` |
| [`auth.yaml`](auth.yaml) | 세션 로그인·소셜·보호 자원 메타데이터, 인가 서버 `/oauth/…` |
| [`mcp.yaml`](mcp.yaml) | MCP Streamable HTTP `/mcp`(POST 한 메시지·배치, GET·DELETE 405) |
