# 변경 기록 — sandcorp-kit (Django)

## 0.3.0

MCP 앱 적용 선행 물결 3(#128–#132) — 새 설정은 모두 없으면 지금 동작 그대로다.

- `MCP["PRINCIPAL_RESOLVER"]`(#128): 앱이 인증을 끝낸 요청을 위한 주체 해석기 `resolve(request) -> Principal`. 설정되면 토큰 읽기·`aud` 검사·`current_principal` 대신 이것이 주체를 정한다(`via` 는 `mcp` 고정). `KitError` 는 그 응답 그대로, 그 밖의 오류는 500 `internal_error` 로 닫는다. 시스템 검사 `kit_mcp.E003`.
- `MCP["LIST"]`(#129): `"visible"`(기본) | `"all"` — `tools/list` 를 스코프로 거를지. `tools/call` 의 스코프 검사는 그대로. 시스템 검사 `kit_mcp.E004`.
- `Tool.confirm="app"`(#130): 앱 소유 2단계 확인. 키트는 `confirm_token` 을 꺼내 `ToolContext.confirm_token`(새 칸)으로 넘기고 처리기를 한 번만 부른다. `Tool.confirm_description`.
- `MCP["CALL_AUDIT"]`(#131): 호출 감사 대체 `begin`·`finish`. `begin` 에는 `AUDIT_ARGS` 제한을 거친 인자 사본이 가고, 훅이 실패해도 도구 결과·감사가 빠지지 않는다(키트 감사 행이 대신 남는다). 시스템 검사 `kit_mcp.E005`·`W002`.
- 비동기(#132): `Tool.handler`·`preview` 가 코루틴이면 await, `http.async_endpoint`·`mcp_urls(asynchronous=True)`. 동기·async 엔드포인트가 같은 본체를 쓴다.

## 0.1.0 (미출시)

- 코어(K01–K03): 테넌트·주체, 목록 규약(`?filter`·`?ordering`·커서), 오류 형식 `KitError`, 필드 공개.
- 감사(K04): `AuditEvent`·`SecurityEvent`·`track(fields=)`·해시 사슬.
- 권한(K05·K06): 스코프·역할(`kit_perm`), 객체 규칙.
- 인증(K07–K10): 세션·CSRF, 소셜 로그인, 자원 서버(JWT·JWKS), 인가 서버.
- MCP(K11·K12): 뼈대, 모델 도구.
- 알림·예약 작업·엑셀·AI(K13–K20): `kit_notify`·`kit_jobs`·`kit_sheets`·`kit_ai`(승인 큐·`RuleRun`).
- 납품 묶음(K24): `tools/kit-vendor` — 휠·sdist·npm tgz·전체 소스·`SHA256SUMS`, `--with-deps`.
- 관문(Y12): `core.outbound` — 바깥 HTTP 는 전송기(`public`·`configured`)만, CIMD 가 처음 옮김. ruff banned-api 에 HTTP·소켓 모듈.
- 관문 이전 — 인증(Y13): 소셜 토큰·사용자 정보(`configured`, `client_secret` 은 `FormField`, 액세스 토큰은 `bearer_to`)·JWKS(issuer 와 같은 출처면 `configured`, 다르면 `public`)가 전송기로. `AUTH.HTTP_TRANSPORT`·`auth.outbound.use_transport` 를 빼고 시험은 `use_network(fakes.network)`.

### 올릴 때

- 첫 납품 판. 옛 판 없음.
- 표시값(W03): 감사 타임라인 `action_label`·`labels`·`shown`, AI 실행 주체 표시 「AI」. 자동화 규칙·제안의
  `*_label`, 연결의 `label`·`kind_label`·`status_label`·`abilities`(설정 `AI.LABELS`). fake 답의 `[fake] ` 접두어와
  규칙 사유의 이벤트 코드를 뺐다.
