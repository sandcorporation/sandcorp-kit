# 변경 기록 — sandcorp-kit (Django)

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
- 외부 식별자 비교(#138): `FederatedSubject`·`FederatedClient`·`ExternalIdentity`·`OAuthClient` 의 외부 식별자 열을 MySQL 에서 이진 collation 으로(`kit_auth.0006`). 이전에는 `sub=ALICE` 가 `alice` 의 사용자로 풀렸다. PostgreSQL·SQLite 열 정의 불변.
