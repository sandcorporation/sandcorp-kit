# 변경 기록 — sandcorp-kit (Django)

## 0.1.0

- 코어(K01–K03): 테넌트·주체, 목록 규약(`?filter`·`?ordering`·커서), 오류 형식 `KitError`, 필드 공개.
- 감사(K04): `AuditEvent`·`SecurityEvent`·`track(fields=)`·해시 사슬.
- 권한(K05·K06): 스코프·역할(`kit_perm`), 객체 규칙.
- 인증(K07–K10): 세션·CSRF, 소셜 로그인, 자원 서버(JWT·JWKS), 인가 서버.
- MCP(K11·K12): 뼈대, 모델 도구.
- 알림·예약 작업·엑셀·AI(K13–K20): `kit_notify`·`kit_jobs`·`kit_sheets`·`kit_ai`(승인 큐·`RuleRun`).
- 납품 묶음(K24): `tools/kit-vendor` — 휠·sdist·npm tgz·전체 소스·`SHA256SUMS`, `--with-deps`.
- 관문(Y12): `core.outbound` — 바깥 HTTP 는 전송기(`public`·`configured`)만, CIMD 가 처음 옮김. ruff banned-api 에 HTTP·소켓 모듈.
- 관문 이전 — 인증(Y13): 소셜 토큰·사용자 정보(`configured`, `client_secret` 은 `FormField`, 액세스 토큰은 `bearer_to`)·JWKS(issuer 와 같은 출처면 `configured`, 다르면 `public`)가 전송기로. `AUTH.HTTP_TRANSPORT`·`auth.outbound.use_transport` 를 빼고 시험은 `use_network(fakes.network)`.
- 물결 1(A01·A02): `AUTH["LOGIN_ID_IN_AUDIT"]`(`raw`·`hash`·`omit`, 기본 `raw`) — 실패·잠금 감사의 로그인 아이디. `AUDIT["TRUSTED_PROXIES"]`·`AUDIT["IP_STORAGE"]` — 감사 요청 IP(신뢰 프록시의 `X-Forwarded-For`). 기본값은 지금 동작 그대로.
- 관리자 UI(K21–K23): `@sandcorp-kit/ui` — 타입 다섯 테마·`AppShell`·목록·상세·대시보드·자동화·가져오기 구성요소, 데모 프런트.
- 코어 확장(X01–X04, #116): `core.ext` — `Slot`·`Slots`·`Adapter`·`Registry`, 알림 채널·AI 제공자·MCP 도구 등의 이전, 계정·테넌트 바인딩 `SlotBinding`(`kit_core.0006`), `manage.py kit_slots`, 점검 `kit_core.E151`·`E152`.
- 코어 도메인 도구(Y01–Y18, #110): 오류 갈래(`core.errors`)와 경계별 이전, 상태 전이표(`core.transitions`), `PhoneNumber`, `OptOut` 정규화, AI·솔라피 바깥 호출의 관문 이전, 운영 설정(`core.ops`·`OpsSettings`), 이벤트 구독(`core.events`·`ProcessedEvent`).
- 기존 결함 고침(사슬 E, #115): 임대 마감 확인(#81), 재집기 뒤 lookup 대기 영속화(#80, `Outbox.lookup_first`), 가져오기 주인 조건(#82·#70).
- 라이선스·고지 정리(W01–W06, #109): `LICENSE` 조항, `NOTICE`, 처리 이력·자동화 화면의 표시값.

### 올릴 때

- 첫 납품 판. 옛 판 없음.
- 표시값(W03): 감사 타임라인 `action_label`·`labels`·`shown`, AI 실행 주체 표시 「AI」. 자동화 규칙·제안의
  `*_label`, 연결의 `label`·`kind_label`·`status_label`·`abilities`(설정 `AI.LABELS`). fake 답의 `[fake] ` 접두어와
  규칙 사유의 이벤트 코드를 뺐다.

## 0.2.0

- 물결 2(A03, #123): `TRUSTED_ISSUERS[i]["scope_map"]` — 발급자 스코프를 키트 스코프 패턴으로 한 번 옮긴다. `AccessToken.scopes` 는 매핑 뒤, `raw_scopes` 가 발급자 원본. 시스템 검사 `kit_auth.E004`.
- 물결 2(A04, #124): MCP `ToolContext` 에 `access`·`request`·`state`(기본값 있음 — 네 칸 생성식 그대로). `tools/call` 마다 `state` 를 새로 둔다.
- 물결 2(A05, #125): `federated_user` 첫 연결 경합 — 행 만들기를 `atomic()` 으로 하고 유일 제약 위반이면 잠금 읽기로 `(iss, sub)` 를 다시 읽는다(같은 사용자면 성공, 다르면 `unmapped_subject`). `ON_FIRST_FEDERATED_LOGIN` 훅은 멱등이어야 한다.
- 물결 2(A06, #126): `AUTH["PROTECTED_PATHS"]` — 접두의 경로 경계에 맞는 경로에서만 Bearer 를 읽는다. 없거나 비면 전 경로(지금 동작). `kit_auth.E003`·`W007`.
- 물결 2(A07, #127): `MCP["AUDIT_ARGS"]`(감사에 남길 인자 키)·`MCP["AUDIT_READ_TOOLS"]`(`all`·`off`·0~1 비율). `kit_mcp.E001`·`E002`.
- 고침(#138): MySQL·MariaDB 에서 외부 식별자(`FederatedSubject.iss`·`sub`, `FederatedClient.iss`·`client_id`, `ExternalIdentity.provider_sub`, `OAuthClient.client_id`)를 대소문자·끝 공백까지 구분한다(`core.dbfields.ExactCharField`, 마이그레이션 `kit_auth.0006`). 이전에는 MySQL 기본 collation 이 `sub=ALICE` 를 `alice` 의 사용자로 풀었다. NO PAD 이진 collation 을 쓴다 — MySQL `utf8mb4_0900_bin`, MariaDB `utf8mb4_nopad_bin`(10.2+, 지원 하한 10.5 에 있다). PostgreSQL·SQLite 열 정의는 그대로.
- 지원 하한(#138): **MySQL 8.0.17 미만은 지원하지 않는다**(NO PAD 이진 collation 이 없다). 시스템 검사 `kit_core.E161` 이 `check --database`·`migrate` 에서 막고, 검사를 건너뛰어도 `kit_auth.0006` 이 `NotSupportedError` 로 멈춘다 — PAD SPACE 로 조용히 넘어가지 않는다. MariaDB 는 영향 없다.

### 올릴 때

- `kit_auth.0006` 은 MySQL·MariaDB 에서 여섯 열의 collation 을 바꾼다. 모델마다 `ALTER TABLE … MODIFY` 한 문장(모두 네 문장 — `FederatedSubject`·`FederatedClient` 는 두 열을 한 문장으로 묶어 표를 한 번만 다시 만든다). `MODIFY` 는 ALGORITHM=COPY(INPLACE 불가)라 복사하는 동안 그 표의 쓰기가 막히고 시간은 행 수에 비례한다 — 쓰기가 적은 때에 적용한다.
- MySQL DDL 은 트랜잭션이 아니다. 문장 사이에서 실패하면 앞 표는 이미 바뀐 채 `kit_auth.0006` 이 미적용으로 남는다. 원인을 고치고 다시 `migrate` 하면 같은 결과로 끝난다(멱등).
- 기존 행은 그대로 유효하다 — 이진 비교는 옛 collation 보다 더 잘게 가르기만 해서 옛 유일 제약 아래의 행이 충돌할 수 없다. 되돌리기(0005)는 대소문자만 다른 행이 생긴 뒤에는 유일 제약 때문에 실패한다.
- MySQL 8.0.17 미만 서버는 `migrate` 가 `kit_core.E161` 로 멈춘다. MySQL 8.0.17 이상 또는 MariaDB 10.5 이상으로 올린 뒤 적용한다.
- 설정을 더하지 않으면 물결 2 의 동작은 이전과 같다.

## 0.3.0

MCP 앱 적용 선행 물결 3(#128–#132) — 새 설정은 모두 없으면 지금 동작 그대로다.

- `MCP["PRINCIPAL_RESOLVER"]`(#128): 앱이 인증을 끝낸 요청을 위한 주체 해석기 `resolve(request) -> Principal`. 설정되면 토큰 읽기·`aud` 검사·`current_principal` 대신 이것이 주체를 정한다(`via` 는 `mcp` 고정). `KitError` 는 그 응답 그대로, 그 밖의 오류는 500 `internal_error` 로 닫는다. 시스템 검사 `kit_mcp.E003`. 주체의 `tenant_id` 가 요청 테넌트 문맥과 없거나 다르면 키트가 403 `tenant_forbidden`(보안 기록 `tenant.resolve`)으로 닫는다.
- `MCP["LIST"]`(#129): `"visible"`(기본) | `"all"` — `tools/list` 를 스코프로 거를지. `tools/call` 의 스코프 검사는 그대로. 시스템 검사 `kit_mcp.E004`.
- `Tool.confirm="app"`(#130): 앱 소유 2단계 확인. 키트는 `confirm_token` 을 꺼내 `ToolContext.confirm_token`(새 칸)으로 넘기고 처리기를 한 번만 부른다. `Tool.confirm_description`.
- `MCP["CALL_AUDIT"]`(#131): 호출 감사 대체 `begin`·`finish`. `begin` 에는 `AUDIT_ARGS` 제한을 거친 인자 사본이 가고, 훅이 실패해도 도구 결과·감사가 빠지지 않는다(키트 감사 행이 대신 남는다). 시스템 검사 `kit_mcp.E005`·`W002`.
- 비동기(#132): `Tool.handler`·`preview` 가 코루틴이면 await, `http.async_endpoint`·`mcp_urls(asynchronous=True)`. 동기·async 엔드포인트가 같은 본체를 쓴다. `async_endpoint` 는 `non_atomic_requests` — `ATOMIC_REQUESTS=True` 앱에서도 200. 입구가 `RESOURCE` 경로 밖이면 시스템 검사 `kit_mcp.W003`.
- `CALL_AUDIT.finish` 가 실패해 대신 남기는 키트 감사 행은 `AUDIT_READ_TOOLS` 샘플링을 하지 않는다(읽기 도구 호출도 언제나 남는다).

## 0.3.1

기존 결함 고침(#141) — 감사에 쓰는 문자열의 NUL.

- 고침: MCP 도구 인자에 NUL(`\u0000`)이 있으면 PostgreSQL 이 감사 행을 `DataError` 로 못 써서(`text`·`jsonb` 는 NUL 을 저장하지 못한다) 호출이 HTTP 500 이 되고 키트 감사 행도, `CALL_AUDIT` 훅이 실패해 대신 남기는 행도 빠졌다. 감사 쓰기 한 곳(`audit.record.save`)이 쓰기 직전에 모든 문자열(키·값, 중첩 포함)의 NUL 을 `\u0000` 6글자 표지로 바꾼다. `record_change`·`record_security`·MCP 호출 감사를 지나는 모든 입구가 같다. 해시 사슬은 바꾼 값으로 계산한다. 도구 인자 자체는 거부하지 않는다. `CALL_AUDIT.begin` 에 가는 사본은 바뀌지 않는다(앱 훅이 자기 저장소에 맞게 처리한다).
- 고침: `approval="human"` 도구(승인 큐 `queue.propose`·`propose_rule`)가 NUL 이 든 `payload`·`draft_text`·`reason` 에서 `DataError`(500)로 멈췄다. 이제 `invalid_args`(`fields` 는 `payload.<경로>`: `["nul"]`)로 거부하고 제안 행을 만들지 않는다. 승인 뒤 그대로 실행되는 인자라 다른 글자로 바꿔 두지 않는다. 같은 저장소에 쓰는 `approve(draft_text·note)`·`reject(note)` 도 NUL 이면 `invalid_args`(`fields`: `draft_text`·`note`)로 거부한다(제안은 `pending` 그대로). 검사는 권한 검사 **뒤**라 권한 없는 요청은 전과 같이 권한 거부와 보안 기록을 받는다.
- 바뀐 점: 감사 객체의 키가 NUL 치환 뒤 같아지면 뒤의 것에 `#2`·`#3`… 을 붙여 둘 다 남긴다. 감사에서 진짜 NUL 이던 값과 글자 그대로 `\u0000` 이던 값은 구별되지 않는다.

### 올릴 때

- **동작 변화**: SQLite·MySQL 은 NUL 을 저장할 수 있어서 이전 판에서는 NUL 이 든 제안 `payload`·`draft_text`·`reason`(과 결정 `note`)이 저장되고 승인 뒤 실행까지 됐다. 이제 모든 DB 에서 `invalid_args` 로 거부한다 — NUL 을 보내던 앱·에이전트는 NUL 을 빼고 보낸다(PostgreSQL 에서는 전에도 500 이었다).
- 설정·마이그레이션 변경 없음. SQLite·MySQL 은 NUL 을 저장했으므로 그 DB 의 감사 행은 이전 판에서 NUL 이 든 채 남아 있을 수 있다 — 바꾸지 않는다.

## 0.4.0

앱 적용 선행 마무리(사슬 R, #120) + 2차 모듈·데모 공개(사슬 D, #119) + 리뷰 정리(사슬 T, #146). 새 설정은 모두 없으면 지금 동작 그대로다. **0.3.1 에서 올리면 마이그레이션이 있다.**

### 올릴 때

- **마이그레이션**: `manage.py migrate` — 새 앱 `kit_storage` 0001, `kit_documents` 0001–0002, `kit_payments` 0001–0002, `kit_privacy` 0001–0003(`INSTALLED_APPS` 에 넣을 때만 필요하다), 기존 앱 `kit_notify` 0007. 0007 은 `WebhookEndpoint.secret` 의 필드 종류만 암호화 필드(`EncryptedField`)로 바꾸는 `AlterField` 하나라 **`migrate` 가 기존 비밀을 봉인하지 않는다**. 옛 평문은 그대로 읽히고, 그 행을 **다음에 저장할 때** 또는 `manage.py kit_privacy rotate`(`kit_privacy` 앱이 있어야 하고 키 묶음이 필요하다)가 돌 때 봉인된다. 그 전까지는 DB 에 평문이 남아 있다 — 백업·복제본·DB 접근 권한을 평문이 있는 것으로 다루고, 다 봉인했는지는 `manage.py kit_privacy keys` 출력의 「봉인 전」 건수가 없어지는지로 확인한다. 봉인한 뒤에는 키를 잃으면 비밀을 풀 수 없다.
- **웹훅을 쓰는 앱은 올리기 전에 암호화 키를 준비한다**: `WebhookEndpoint.secret` 이 암호화 필드가 되어 저장할 때 `core.crypto` 가 키 묶음을 요구한다 — **privacy 앱을 쓰지 않아도, `AUTH["KEY_ENCRYPTION_KEY"]` 와는 별개로** 그렇다. `[privacy]` extras(cryptography)를 설치하고, 환경 변수 `KIT_ENCRYPTION_KEYS`(`kid:키`, 첫 키가 쓰기 키)와 `KIT_BLIND_INDEX_KEY`(`id:키`)를 준비한다(또는 `SANDCORP_KIT["CRYPTO"]` 의 `KEYS`·`INDEX_KEY`, 고객 KMS 면 `set_key_provider`). 키 없이 운영 조건에서 웹훅 엔드포인트를 저장하면 `KitConfigError` 가 난다(`TESTING`·`DEMO_MODE`·`ALLOW_FAKE` 에서만 개발 키). **그 키를 보존한다** — 잃으면 봉인된 웹훅 비밀을 풀 수 없고(`DecryptionFailed`), 키를 바꿀 때는 옛 키를 묶음에 남기고 `kit_privacy rotate` 로 다시 봉인한다.
- **의존성(extras)**: 새 extras `s3`(boto3)·`documents`(weasyprint·pypdf)·`privacy`(cryptography). 쓰는 모듈의 것만 깐다.
- **동작 변화 — 시스템 점검 `kit_auth.W001`**(세션 쿠키 `Secure` 경고)은 이제 **`check --deploy` 에서만** 난다. 일반 `check --fail-level WARNING` 이 이 경고에 기대 있었다면(드물다) CI 에 `--deploy` 를 더한다. HTTP 로 개발하는 앱은 W001 억제 한 줄을 지워도 된다. W002–W005 는 일반 점검 그대로다.
- **동작 변화 — 사슬 D 고침**: 발급자 응답의 `signer_name` 은 가린 이름이다(원문이 필요하면 앱이 따로 보관). 서명 요청은 `HASH_CHAIN` 이 꺼져 있으면 `FeatureUnavailable`.
- **동작 변화 — 사슬 T**: 재조회가 `Seen.UNKNOWN` 으로 끝난 Outbox 행도 운영 알림(`kit_ops_alert`)을 보낸다(워커가 한 번). `FunctionHandler` 를 같은 topic 에 다른 함수로 거는 것은 `RegistryConflict`. 0.2.0 이전에서 올리는 곳은 `kit_notify` 0005 가 큰 `Message` 표에서 오래 걸릴 수 있어 점검 시간에 올리고 `manage.py kit_slots unassigned` 로 빈 행을 확인한다.
- **새 점검**: `kit_auth.E005`(`AUTH["ON_BEARER_REJECTED"]` 를 함수로 불러올 수 없음), `kit_core.W181`(읽지 않는 옛 설정 키).
- 공개 API 추가(앱이 쓸 수 있다): 설정 `AUTH["ON_BEARER_REJECTED"]`, 함수 `sandcorp_kit.auth.resource.notify_bearer_rejected`·상수 `BEARER_REJECTION_REASONS`, `sandcorp_kit.core.asgi.application`, 새 모듈 `kit_storage`·`kit_documents`·`kit_payments`·`kit_privacy`.

### 사슬 R — 앱 적용 선행(#142 #133 #148)

- 추가(#142): `AUTH["ON_BEARER_REJECTED"]` = `모듈.함수(request, reason)` — Bearer 401 을 내기 직전에 입구마다 한 번 부른다(HTTP `BearerMiddleware`, MCP 동기·async 엔드포인트, `PROTECTED_PATHS` 밖 Bearer 를 받은 MCP). 사유는 닫힌 목록: 토큰 검증 사유(`malformed`·`untrusted_issuer`·`typ`·`alg`·`unknown_kid`·`claims`·`signature`·`issuer`·`audience`·`expired`·`not_yet_valid`), `unmapped_subject`·`inactive_user`·`unknown_client`, MCP 입구의 `missing`·`outside_protected_paths`·`unverified`. 토큰 원문·클레임 값은 넘기지 않는다. **응답 본문·헤더는 그대로**이고 설정이 없으면 이전 동작이다. 훅이 던져도 응답은 바뀌지 않는다(`sandcorp_kit.auth` 로거에 예외 클래스 이름만). `MCP["PRINCIPAL_RESOLVER"]` 가 켜져 있으면 인증은 앱 몫이라 불리지 않는다.
- 바뀐 점(#133): `kit_auth.W001` 을 `check --deploy` 전용으로(`check_session_cookie_secure`, `deploy=True`). W002–W005 는 일반 점검 그대로.
- 정리(#148, 시험): CPU 한도 근처로 흔들리던 시험 셋의 비용을 줄였다(한도는 그대로). 저장소를 훑는 검사기 `tools/check_adapters.py`·`check_tenancy.py` 는 트리마다 `ast.walk` 를 한 번만 돌고 `parse_paths`/`check_parsed` 로 나뉜다(`check_paths` 는 그대로).

### 사슬 D — 2차 모듈·데모 공개(K25–K33, #119)

- 새 모듈: 파일 저장소 `kit_storage`(K25, 슬롯 `storage.backend` — fake·local·s3, 서명 주소, `KitFileField`), 문서 PDF `kit_documents`(K26–K27, 번호·스냅숏·서명 요청, WeasyPrint 자식 프로세스), 결제 `kit_payments`(K28, 토스·포트원·fake, 일할·월 정산), 개인정보 노출 통제 `kit_privacy`(K29–K31, `pii` 마스킹·`reveal`·접속기록·보관·파기·암호화 필드 `EncryptedField`), 운영 묶음(K32, `kit_check --deploy`·`kit_watchdog`·`ops/`), 공개 데모(K33, `kit_check --demo`·`AUTH["CIMD_ALLOW"]`·데모 앱 `public`). 규약은 `spec/modules/{storage,documents,payments,privacy,ops}.md`.
- 공개 데모(K33): `kit_check --demo`(fake 아닌 어댑터·실 키·실 수신 번호 검사), 인증 설정 `AUTH.CIMD_ALLOW`(허용 client_id 목록, 목록 밖은 가져오기 전에 거부), 데모 앱 `public`(체험 계정·방문자 임시 테넌트·IP 한도·매일 04:00 초기화·`/api/demo/status`·robots), 운영 겹침 `ops/django/compose.public.yml`.
- 운영 묶음(K32): `kit_check --deploy`(옵트인, DEBUG·SECRET_KEY·서명·암호화 키·TLS·백업 설정), `kit_watchdog`(워커·디스크·백업·Outbox·작업·미확정·어댑터 health 를 운영자 메일·문자로, 같은 문제는 한 번), `ops/`(Dockerfile·compose·백업·복원 점검·systemd·종단 시험). 데모 의존성 그룹 `ops`(gunicorn·psycopg).
- 개인정보 리뷰 고침(K30·K31, #119): 만료 파기 줄 재적용 오류·복원 뒤 법정 보관 표지 복원(원장 `holds`), 못 지운 파일 상태(`PendingFile`·`/readyz` `files_pending`, `kit_privacy.0003`), 보관 중 결제는 `privacy.reveal` 로만 조회(`PiiPolicy.check_held`), 수강생 파기가 알림·문의·AI 기록·제안·견적서까지, 마스킹한 상세 조회 접속기록, 접속기록 NUL 치환, 로그·감사 메타의 `name` 마스킹(`pii_names()` 인자 제거).

#### 사슬 D 영역 B 리뷰 고침(#25 #28 #29) — 저장소·문서·서명

- 고침: 저장소 `complete` 가 행 잠금 안에서 검증·전이·원본 삭제를 한다. 같은 파일을 동시에 완료한 경합에서 진 쪽이 이긴 쪽이 쓴 객체를 지우지 못한다(PostgreSQL·MySQL 에서 시험, SQLite 는 행 잠금이 없어 건너뛴다).
- 고침: 저장소는 파일 행에 기록된 어댑터·계정으로 읽고(`read_bytes`·`download_url`)·완료하고·지운다. 새 업로드만 현재 바인딩을 따른다. 기록된 계정이 사라졌으면 다른 계정으로 대신하지 않고 `RecordedAccountMissing` 으로 멈춘다.
- 고침: 파일 삭제는 상태 전이·이벤트·바이트 삭제를 한 트랜잭션으로 한다. 바이트 삭제가 실패하면 모두 되돌아 행이 그대로 남아 다시 지울 수 있다. `sweep` 은 행마다 실패를 잡고 끝까지 돈 뒤 첫 오류를 올린다. 데모 `booking.attachments.remove` 도 연결 삭제와 파일 삭제를 한 트랜잭션으로 묶는다.
- 고침: 서명 요청이 교체·재발급·무효·형제 서명으로 만료될 때도 요청마다 감사 행(`documents.sign.expire`)을 남기고 메시지를 지운다(`_close` 한 길).
- 고침: 발급자 응답의 `signer_name` 은 가린 이름(김서명 → 김*명)이다. 원문은 나가지 않는다.
- 바뀐 점: 서명 요청은 `HASH_CHAIN` 이 꺼져 있으면 `FeatureUnavailable` 로 거부된다(W004 문구를 맞춤).
- 고침: 파기한 정보주체의 파일을 다시 지우다 실패한 로그는 예외 종류 이름만 남긴다(원문·traceback 없음).
- 고침: PG 재조회가 「기록 없음」이라 `unknown` → `ready` 로 돌리는 결제 전이도 업무 감사(`payments.payment.ready`)를 남긴다. 결제 전이는 전부 감사된다.
- 고침: 공개 데모의 PDF 입구(견적·계약·정산서·문서 재시도)가 현재 사용량에 만들어질 PDF 의 예약분(`PDF_RESERVE_BYTES`, 기본 1MiB)을 더해 상한을 본다. 넘으면 만들기·저장 전에 503 `demo_full`.
- 고침(시험): `kit_core` 0004 되돌림 시험이 끝에 되돌린 앱 전부(`kit_notify` 0005~0007 포함)를 원래 끝점으로 되돌려 뒤 시험의 DB 가 어긋나지 않는다. `kit_core` 0002 되돌림 시험(`test_core_ops`)도 같은 꼴로 고쳤다 — 조상 상태로 되돌려 CPU 1.09s → 0.57s.

- 올릴 때: 발급자 응답의 `signer_name` 을 그대로 쓰던 앱은 가린 값을 받는다 — 원문이 필요하면 앱이 따로 보관한다.

### 사슬 T — 리뷰 남은 사소·스멜 정리(#146)

- 고침(#114): notify SMTP 채널 — DATA 250 으로 접수된 뒤 QUIT 의 시간 초과·소켓 오류가 `Transient`(재시도)가 되어 메일이 두 번 나가던 것을 고쳤다. 연결 닫기 실패는 운영 로그만 남긴다.
- 바뀐 점(#114): 재조회가 `Seen.UNKNOWN` 으로 끝나 `unknown` 이 된 Outbox 행도 `NeedsHuman` 처럼 운영 알림(`kit_ops_alert`, boundary `worker outbox:<topic>`)을 보낸다.
- 고침(#114): `GuardedBackend` 가 `BaseEmailBackend` 의 하위이고, `with` 로 열다 실패하면 닫는다.
- 추가(#114): 시스템 점검 `kit_core.W181` — 지금은 읽지 않는 옛 설정 키(`AUTH.HTTP_TRANSPORT`·`AI.PROVIDERS`·`NOTIFY.CHANNELS`)가 남아 있으면 경고.
- 정리(#114): 데모 설정(`config.settings`)이 시험 앱을 찾아 넣지 않는다. 시험은 `tests.settings`(pytest·mypy)가 더한다.
- 문서(#114): `enqueue(max_attempts>8)` 도 재시도 간격표를 처음부터 다시 돈다 — 재큐와 같은 규칙으로 못 박고 벡터 `outbox-retry#higher_max_attempts_cycles_intervals` 를 더했다(동작 그대로).
- 고침(#118): AI 용도 경로의 대체 모델 계정이 설정 오류면 앞 모델을 부르기 전에 멈춘다 — 첫 `AiRun`·예약액이 남지 않는다(경로의 모든 제공자를 예약 전에 해석).
- 추가(#118): `sandcorp_kit.core.asgi.application` — uvicorn·daphne 도 WSGI 처럼 키트 점검(E 수준)이 틀리면 기동하지 않는다. 기동 점검 본체는 `core/startup.py`.
- 고침(#118): `FunctionHandler(f1)`·`(f2)` 를 같은 topic 에 걸면 조용히 덮지 않고 `RegistryConflict`(같은 함수의 다시 선언은 갱신).
- 바뀐 점(#118): 재조회 `unknown` 의 운영 알림은 워커가 한 번 낸다(notify 처리기가 따로 내던 알림을 뺐다). 재조회를 지원하지 않는 채널도 `unknown` 이면 알린다.
- 정리(#118): 테넌트 행이냐의 갈래는 `scoped.update_rows` 한 곳(임대·전이표가 각자 가르지 않는다). 테넌트 행이 아닌 `WebhookEndpoint` 의 쓸데없는 `check_tenancy` 허용 표지를 뺐다. 시험 conftest 의 `TESTING` 채우기가 시험 모듈 상수 딕셔너리를 고치지 않는다.
- 알려진 한계(#118): `health` 의 마지막 결과 기억(`_memo`)은 프로세스 안에만 있다(프로세스 수만큼 호출이 늘 수 있음 — core.md 「health」). `kit_notify` 0005 는 큰 `Message` 표에서 채우는 동안 같은 트랜잭션에서 잠기고 설정이 틀리면 조용히 비워 둔다 — 이미 배포돼 고치지 않는다. 0.2.0 이전에서 올리는 곳은 점검 시간에 올리고 `manage.py kit_slots unassigned` 로 빈 행을 확인한다.
- 정리(#117): `AUTH` 설정 읽기는 `auth_settings()`(`AuthSettings` 필드) 한 방식이다 — `auth_section().get(...)` 날 읽기를 `social`·`server`·`cimd`·`issuer`·`resource`·`tokens`·점검·`kit_mcp_tools` 에서 옮겼다. 설정 키·기본값은 그대로.
- 정리(#117): `auth.outbound.use_network`·`auth.cimd.use_fetcher` 가 `core.override.Override` 를 쓴다(시각·식별자·난수원과 같은 바꿔 끼우기 꼴).
- 정리(#117): 임대 다시 잡기 조건·넘겨받기를 `core/lease.py`(`expired`·`take_over`)로 모았다 — Outbox·JobRun 집기 질의와 AI 걸림·제안 다시 잡기가 같은 식. 열 이름(`locked_until`·`lease_until`)은 통일하지 않는다(롤링 배포 중 옛·새 워커가 다른 열을 쓰게 됨).
- 고침(시험, #117 곁): `test_mcp_nul_audit::test_batch_with_nul_keeps_every_row` 가 ULID id 순서(같은 ms 안 무작위)에 기대 약 4분의 1 꼴로 흔들리던 것을 행별 결과를 세는 단언으로 바꿨다.
- 고침(#117 인계): `sheets.importing.purge_expired` 가 보관 기간과 임대 마감이 모두 지난 `committing` 행(확정이 죽은 채 남음)의 원본을 지워 `expired` 로 만든다. 임대가 살아 있는 `committing` 만 건너뛴다. 벡터 `transitions/importjob#purge`·`sheets/transitions.json` 갱신.
- 정리(#117 인계): `lease.held(strict=)`(ImportJob 확정 `_mine` 의 `>` 경계가 같은 식을 씀)·`renew`·`keep` 의 `field` 인자·`lease.turns`(워커·jobs 의 남은 행 임대 잇기 꼴 하나)·`_lost` → `_lease_lost` 이름.

## 0.5.0

인가 계약 벡터(`spec/vectors/auth/`)를 표준·실제 발급자에 맞춘 판(#153: #154 #155 #156 #157). **벡터가 바뀌어 Spring 판(#56)이 이 판의 벡터를 따라와야 한다.** 새 설정은 모두 없으면 지금 동작 그대로다 — 단 하나, 표준을 어기던 `/token` 의 `resource` 필수는 예외다(아래 첫 줄).

### 올릴 때

- **동작 변화 — `/oauth/token` 의 `resource` 는 선택(RFC 8707, #154)**: 코드·리프레시 요청에 `resource` 가 없으면 이제 `invalid_target` 이 아니라 인가 때 묶인 자원으로 발급한다(200). 주면 정확히 하나이고 묶인 값과 같아야 하며, 등록 안 된 값·다른 값·여러 값은 여전히 `invalid_target`. `authorize` 는 그대로 필수다. 「token 에 resource 가 없으면 거절」을 시험·계약 시험으로 기대하던 곳은 바꾼다.
- **동작 변화 — `TRUSTED_ISSUERS[i]["typ"]` 비교(#156)**: 설정 값도 소문자·`application/` 접두를 뗀 꼴로 읽는다. 전에는 `"typ": "JWT"` 처럼 대문자가 든 설정이 어떤 토큰과도 맞지 않았다(헤더만 소문자로 바꿔 비교) — 그런 설정이 있었다면 이제 그 토큰을 받는다. 공개 타입: `TrustedIssuer.typ` 이 `str` → `tuple[str, ...]`. `TrustedIssuer(typ="x")` 처럼 str 을 넘기던 앱도 그대로 동작한다 — 만들 때 설정과 같은 규칙(`parse_typ`)으로 튜플로 읽는다(`"at+jwt"` → `("at+jwt",)`). 읽지 않으면 `in` 이 부분 문자열 검사가 되어 `JWT`·`""` 가 통과하므로(fail-open) 거부하지 않고 정규화로 닫았다. 빈 문자열·빈 튜플은 `typ` 을 보지 않는다는 뜻 그대로, 튜플 안의 빈 문자열·문자열이 아닌 값은 `ImproperlyConfigured`.
- **시험 도구**: `FakeIssuer.token(typ=None)` 이 이제 정말 `typ` 헤더 없는 토큰을 낸다(전에는 PyJWT 가 `JWT` 를 채웠다). `typ=""` 도 같다(헤더를 뺀다). `typ=None`·`""` 이 `JWT` 로 통과하던 것에 기대던 시험은 `typ=` 을 명시한다.
- **새 설정(모두 기본 = 지금 동작)**:
  - `AUTH["REFRESH_REUSE_GRACE"]`(초, 0~300, 기본 0, #155): 양수면 회전 직후 그 시간 안의 재전송에 같은 후속 리프레시 토큰을 돌려준다(그 밖은 재사용 — 패밀리 폐기). 유예 재전송은 그 패밀리의 클라이언트가 낼 때만 인정하고, 다른 클라이언트가 이미 쓴 토큰을 내면 유예 0 과 같이 패밀리 폐기 + `auth.token.reuse_detected` 다. 켜면 후속 토큰 값이 옛 토큰에서 서버 비밀(`SECRET_KEY`)로 정해진다. 켜기 전에 만든 후속 토큰은 유예 재전송이 안 된다(재사용 처리). **`SECRET_KEY` 를 바꾸면 리프레시 토큰의 해시 조회가 모두 실패해 유예 설정과 상관없이 모든 리프레시 토큰이 `invalid_grant` 가 된다**(폐기·알람은 없고 0.4.0 부터 같은 동작이다) — 이 설정이 새로 만드는 위험은 아니다.
  - `TRUSTED_ISSUERS[i]["typ"]`: 문자열 하나(예전 모양) 또는 목록(`["at+jwt", "JWT"]`, #156). 기본 `at+jwt`. `JWT` 를 허용하면 그 발급자의 ID 토큰을 `typ` 으로는 못 막는다 — `aud` 가 액세스 토큰과 ID 토큰에서 다른 발급자만 허용한다.
  - `TRUSTED_ISSUERS[i]["check_nbf"]`(불리언, 기본 true, #157): false 면 그 발급자의 `nbf` 를 보지 않는다(미래·숫자 아닌 값도 통과).
- **새 점검**: `kit_auth.E006`(`REFRESH_REUSE_GRACE` 가 0~300 정수가 아님), `kit_auth.E007`(`TRUSTED_ISSUERS[i].typ` 모양), `kit_auth.E008`(`TRUSTED_ISSUERS[i].check_nbf` 가 불리언이 아님).
- 공개 API 추가: `sandcorp_kit.auth.conf.refresh_reuse_grace`, `sandcorp_kit.auth.tokens.parse_typ`·`parse_check_nbf`·`normalize_typ`·`TrustedIssuer.accepts_typ`·`TrustedIssuer.check_nbf`, `sandcorp_kit.auth.issuer.successor_of`. `auth.issuer.find_refresh_token(value, client)` 는 이제 `(행, 유예 재전송인가)` 쌍을 돌려준다(내부용).

### 벡터 변화(`spec/vectors/auth/`)

`authorization.json`

| 사례 | 전 | 후 |
|---|---|---|
| `token_without_resource` | 400 `invalid_target` | 200 |
| `refresh_without_resource` | 400 `invalid_target` | 200 |
| `refresh_reused` | 400 `invalid_grant` | 같음 + `successor_after: invalid_grant`(첫 후속 토큰도 죽는다). 유예 없는 기본 설정 |
| `token_unregistered_resource`·`refresh_unregistered_resource` | 없음 | 더함: 400 `invalid_target` |
| `refresh_reused_within_grace`(유예 30초, 10초 뒤)·`refresh_reused_at_grace_boundary`(30초 뒤) | 없음 | 더함: 200, 같은 후속 토큰(`same_successor`), 그 토큰은 계속 쓸 수 있다 |
| `refresh_reused_after_grace`(31초 뒤) | 없음 | 더함: 400 `invalid_grant`, 후속 토큰도 죽는다 |
| `refresh_reused_within_grace_without_resource`(10초 뒤, resource 생략) | 없음 | 더함: 200, 같은 후속 토큰, 그 토큰은 계속 쓸 수 있다 |
| `refresh_reused_within_grace_other_resource`(10초 뒤, 다른 resource) | 없음 | 더함: 400 `invalid_target`, 후속 토큰은 산다(폐기 없음) |
| `refresh_reused_within_grace_other_client`(10초 뒤, 다른 클라이언트가 냄) | 없음 | 더함: 400 `invalid_grant`, 패밀리 폐기(후속 토큰도 죽는다) |

`resource-token.json`

| 사례 | 전 | 후 |
|---|---|---|
| `typ_missing` | `typ` 거부 | 같음(이제 정말 헤더 없는 토큰을 낸다) |
| `typ_jwt_allowed_by_issuer`·`typ_at_jwt_still_allowed_with_list`·`typ_allowed_is_case_insensitive`·`typ_single_string_form` | 없음 | 더함: 통과 |
| `typ_single_string_form_refuses_others`·`typ_outside_issuer_list`·`typ_missing_with_issuer_list` | 없음 | 더함: `typ` 거부 |
| `typ_jwt_allowed_id_token_shape_aud_is_client_id`·`typ_jwt_allowed_id_token_shape_aud_is_resource`(`JWT` 허용 발급자, `client_id` 클레임 없는 ID 토큰 모양) | 없음 | 더함: `claims` 거부 |
| `nbf_in_future`·`nbf_not_number` | `not_yet_valid`·`claims` | 같음(기본·`check_nbf: true`) |
| `nbf_check_explicit_on` | 없음 | 더함: `not_yet_valid` |
| `nbf_in_future_ignored_when_check_off`·`nbf_not_number_ignored_when_check_off`·`nbf_absent_passes_either_way` | 없음 | 더함: 통과(`check_nbf: false`) |

실행기 쪽 새 키: 사례의 `settings`(인가 서버 설정 덮어쓰기)·`reuse_after`(재전송 전 흘릴 초)·`issuer_config`(발급자 설정 덮어쓰기), `expect` 의 `same_successor`·`successor_after`. 알려진 한계: 유예 재전송이 같은 후속 토큰을 주려면 토큰 값이 옛 토큰에서 정해져야 해서(저장은 해시만) 유예를 켠 발급자에서만 그렇다.

## 0.6.0

설정으로 선언한 OIDC 발급자로 세션 로그인(#165)과 자원 서버 서비스 클라이언트 관리(#175)를 더한 판. 새 설정은 모두 없으면 지금 동작 그대로다. 마이그레이션이 하나 있다(`kit_auth.0007`, 아래 첫 줄). Spring 판은 두 기능 모두 아직 없다.

### 올릴 때

- **마이그레이션 `kit_auth.0007_external_identity_issuer`**: `ExternalIdentity.issuer` 열을 더한다(`CharField(512)`, `blank`·`default=""`·`db_default=""` — 열 추가만이라 롤링 배포에서 옛 코드가 새 열을 몰라도 `INSERT` 가 된다). 기존 행은 모두 `issuer=""` 로 남고, 구글·카카오·네이버 프리셋 행은 그대로 정상이다(프리셋 프로필의 `issuer` 도 빈 값이라 비교가 같다 — 동작 불변). **설정 OIDC 제공자의 신원은 `(이름, sub)` 로 찾고 `issuer` 를 함께 못 박는다**: 연결할 때 검증한 ID 토큰의 `iss` 를 저장하고, 찾은 행의 `issuer` 가 지금 설정 발급자와 다르면 로그인(401)·연결(409)을 거부하며 `issuer_changed` 를 감사에 남긴다(다시 묶지 않는다). 설정 OIDC 제공자는 이 판이 처음이라 빈 `issuer` 행이 정상으로 있을 수 없다 — 있다면(수동으로 만든 행 등) 로그인을 거부하므로 앱이 행의 `issuer` 를 직접 채워야 쓴다. `(이름, sub)` 유일 제약은 그대로다.
- **공개 API — 서비스 클라이언트 관리 함수는 `principal` 키워드 필수(#175)**: `sandcorp_kit.auth.clients` 의 쓰기 함수 `register_client`·`remove_role`·`disable_client`·`enable_client` 는 `principal` 을 **키워드 필수**로 받는다(`list_clients` 는 아니다). 테넌트 역할 배정·해제는 `perm.roles.assign_role` 과 같은 지킴(`perm.roles.authorize_client_role` — `member.manage`·자기보다 넓은 역할 거부)을 지나고, 전역 끄기·켜기는 운영자(`system` 주체)만 한다. 감사 행위자는 넘긴 `principal` 이다. 새 함수라 옛 호출 코드는 없지만, 문맥 없이 주체를 만들어 부르던 임시 코드가 있었다면 주체를 넘겨야 한다. 명령은 `system` 주체 `cli:kit_clients`(via `cli`)를 넘긴다.
- **새 설정(모두 기본 = 지금 동작)**:
  - `AUTH["PROVIDERS"][<이름>]` 의 OIDC 발급자: `{"type": "oidc", "issuer"(https), "client_id", "client_secret", "redirect_uri"(선택), "authorize_url"·"token_url"·"jwks_uri"(선택 — 없으면 `<issuer>/.well-known/openid-configuration` 발견 문서), "scope"(기본 `openid`), "id_token_alg"(`RS256` 기본·`EdDSA`)}`. 이름은 프리셋(구글·카카오·네이버)이 아니어야 한다. 발견 문서는 issuer 와 같은 출처에서만 받고 세 끝점은 https 여야 한다(`OUTBOUND.ALLOW` 가 그 출처를 연 개발 환경만 http). 설정 issuer = 발견 문서 issuer = 토큰 `iss` 를 글자 그대로 비교한다(끝 슬래시·대소문자 정규화 없음).
  - `AUTH["ALLOW_SOCIAL_LOGIN"]` = `"모듈.함수"`(sub 허용 훅), `(profile: SocialProfile) -> bool`. 로그인마다, 연결 조회·`ON_FIRST_SOCIAL_LOGIN` 보다 먼저 부른다. `True` 만 들이고 거부·예외·그 밖의 값은 세션 없이 보안 기록 `not_allowed` 다. 설정하지 않으면 훅은 없다. 프리셋 제공자에도 걸린다.
  - `DOCUMENTS["RENDER_FORKSERVER"]`(불리언, 기본 `True`): Linux 에서 PDF 렌더러를 부모 프로세스마다 미리 띄워 렌더링마다 `fork` 한다(렌더링 한 번 약 0.06초). 끄면 렌더링마다 새로 띄운다(0.5.0 까지의 동작). 상주 메모리 약 60~76MB 가 렌더링하는 프로세스마다 늘고 처음 렌더링에 CPU 약 0.5초가 붙는다 — 메모리가 빠듯한 일꾼은 `False`. `libharfbuzz-subset`(Debian·Ubuntu `libharfbuzz-subset0`)이 있으면 글꼴 부분집합이 훨씬 빠르다(운영 이미지 `ops/django/Dockerfile` 는 깐다). 기본이 켜짐이라 이 항목만 동작이 바뀐다 — PDF 의 글자·쪽·글꼴 이름은 같다.
- **새 명령**: `manage.py kit_clients federated add <iss> <client_id> <role> [--tenant <slug>] [--name …]`·`remove-role <iss> <client_id> <role> [--tenant <slug>]`·`disable <iss> <client_id>`·`enable <iss> <client_id>`·`list [--iss <iss>]`. 역할 배정은 테넌트별이라 다중 테넌트 모드에서 `--tenant` 가 필수고, 단일 모드는 기본 테넌트다. 바뀐 게 없으면 `unchanged …` 를 출력하고 감사에 남기지 않는다. 변경 기록 `auth.client.registered`·`role_assigned`·`role_removed`·`disabled`·`enabled`(`meta` 에 `iss`·`client_id`·`role`·`tenant`).
- **새 점검**: `kit_auth.E009`(`AUTH["ALLOW_SOCIAL_LOGIN"]` 를 함수로 불러올 수 없음), `kit_auth.E010`(OIDC 제공자 설정 — `type`·프리셋 이름 충돌·`issuer` https·`id_token_alg`·`scope` 의 `openid`).
- **새 거부 사유·감사**: 소셜 로그인 거부 `social_discovery`(콜백 응답 `reason: discovery`)·`not_allowed`(훅 거부)·`issuer_changed`. 훅 거부 감사의 `sub` 는 `LOGIN_ID_IN_AUDIT` 을 따른다(`raw` 일 때만 원문, `hash` 는 `sub_hash`, `omit` 은 없음).
- **공개 API 추가**: `sandcorp_kit.auth.social.SocialProfile.issuer`(기본 `""`), `sandcorp_kit.auth.discovery`(`discover`), `sandcorp_kit.auth.session.audit_identifier`, `sandcorp_kit.auth.clients`(위 함수들·`ClientInfo.changed`), `sandcorp_kit.perm.roles.authorize_client_role`, `sandcorp_kit.audit.record.record_change(global_row=False)`(`True` 면 전역 행의 변경을 문맥 테넌트에 넣지 않는다 — 기존 호출은 그대로). 시험 도구 `sandcorp_kit.auth.testing.FakeOidcIssuer`.
- **저장소 검사**: `tools/check_clients.py`(`K001`)가 `FederatedClient`·`ClientRoleAssignment` 의 직접 쓰기를 막는다(허용: `auth/clients.py`·마이그레이션·시험·줄 끝 `# check_clients: allow — <까닭>`). 소비 앱이 이 모델을 직접 쓰고 있다면 서비스 함수로 옮긴다. 납품 묶음의 데모 시험 도우미에 `oidc_hooks.py` 가 더해졌다.
- 규약 정본은 `spec/modules/auth.md`(「설정 OIDC 제공자」·「서비스 클라이언트 관리」)다. 신원 모델(`ExternalIdentity`)에는 `issuer` 칸이 이번에 더해졌다.

## 0.6.1

소셜 연결(link)이 `ALLOW_SOCIAL_LOGIN` 훅을 건너뛰던 빈 곳을 막고(#182), 소셜 길만 붙이는 공개 함수를 더한 패치 판(#181). 마이그레이션·새 설정 키 없음.

### 올릴 때

- **동작 변화 — link 도 `ALLOW_SOCIAL_LOGIN` 을 부른다(#182)**: `intent=link` 콜백(`social.link()`)이 로그인과 같은 `AUTH["ALLOW_SOCIAL_LOGIN"](profile)` 를 부른다(최근 인증 확인 뒤, 연결 행을 찾기 전). 훅이 `True` 가 아니면(거부·예외·그 밖의 값) `ExternalIdentity` 행을 만들지 않고 401 `identity_not_linked`, 보안 기록 `auth.identity.link_refused` `meta.reason` = `not_allowed`(`meta` 는 로그인 거부와 같다 — `provider`·`issuer`·`sub`(`LOGIN_ID_IN_AUDIT`)). 훅을 설정하지 않았으면 부르지 않아 지금 동작 그대로다. 훅이 sub 허용 목록이던 앱은 로그인에서 거부되던 sub 가 link 로는 이어지던 길이 닫힌다 — 이미 이어진 행은 건드리지 않는다. 훅이 있는 앱은 link 하는 sub 도 훅이 들이는지 확인한다.
- **공개 API 추가 — `sandcorp_kit.auth.http.social_urls(*, link=True)`(#181)**: 소셜 `start/`·`callback/` 두 길만 돌려준다 — `path("kit/auth/", include(social_urls()))`. 비밀번호 로그인·재설정·TOTP·연결 해제·`social/identities/` 는 붙지 않는다. route 이름은 `auth_urls()` 와 같고(`kit-auth-social-start`·`kit-auth-social-callback`) `auth_urls()` 는 그대로다(내부에서 `social_urls()` 를 쓴다). 앱이 `[r for r in auth_urls() if r.name in …]` 로 거르던 코드는 이 함수로 바꾼다.
- **`social_urls(link=False)`**: 로그인만 받는다. `intent=link` 시작은 400 `invalid_args`(`fields.intent`: `["invalid"]`)로 거부하고, 콜백이 `link` 시도를 받아도 거부한다 — 신원은 만들지 않고 보안 기록 `auth.identity.link_refused` `meta.reason` = `link_disabled`. 기본 `link=True` 는 지금 동작 그대로.
- **새 감사 사유**: `auth.identity.link_refused` 의 `not_allowed`·`link_disabled`. 규약 정본은 `spec/modules/auth.md`(「설정 OIDC 제공자」 — 허용 훅·소셜 길만 붙이기)다.

## 0.7.0

상태 백엔드(#168: #169 #170 #171 #172 #173 #174)를 더한 판. 리프레시 토큰 저장소·이름 붙은 잠금·휘발 캐시를 포트 셋으로 나누고 설정 하나(`KIT_STATE_BACKEND`)로 db·redis·memory 를 고른다. **설정을 하나도 바꾸지 않으면 동작이 그대로다**(기본 `db`) — 새 마이그레이션 없음, 기존 인가 벡터(`spec/vectors/auth/`)·시험은 고치지 않았다. 다만 db 에서도 아래 「동작 변화」 둘과 공개 이름 변경(`new_refresh_token` 없어짐 등)은 있다. Spring 판은 이 포트 계약만 정해 두었고 구현은 아직 없다.

### 올릴 때 — 업그레이드 주의

- **마이그레이션 없음.** 새 열·표가 없다. db 백엔드는 기존 `kit_auth` 표(`RefreshTokenFamily`·`RefreshToken`)를 그대로 쓴다. `kit_auth` 마이그레이션 최신은 0.6.0 의 `0007` 그대로다.
- **새 설정(Django 설정 이름이다 — `SANDCORP_KIT` 안이 아니다. 모두 기본 = 지금 동작)**:
  - `KIT_STATE_BACKEND` — `db`(기본)·`redis`·`memory`.
  - `KIT_STATE_BACKENDS` — `{"refresh"|"lock"|"cache": 백엔드}` 포트별 덮어쓰기(선택).
  - `KIT_STATE_REDIS_URL` — redis 를 고른 포트가 있을 때 필수.
  - `KIT_STATE_REDIS_PREFIX` — redis 키 접두(기본 `kit`).
  - Django `CACHES` 는 따르지 않는다. 기존 `SANDCORP_KIT["AUTH"]["REFRESH_REUSE_GRACE"]`(0~300초, 기본 0)는 그대로이고 세 백엔드가 같은 유예 계약(0.5.0)을 따른다.
- **새 extras `redis`**(`pip install 'sandcorp-kit[redis]'`, `redis>=5.0`): redis 를 고른 포트가 있을 때만 필요하다. 처음 쓸 때 import 하므로 기본 설치·다른 extras 는 의존성이 늘지 않는다.
- **새 기동 검사 `kit_core.E201`~`E206`**: E201 `KIT_STATE_BACKEND` 값 오류·E202 `KIT_STATE_BACKENDS` 형식·포트·백엔드 이름 오류·E203 `memory` 인데 `DEBUG` 꺼짐·E204 `memory` 인데 다중 프로세스 감지·E205 `redis` 인데 패키지 없음·E206 `redis` 인데 `KIT_STATE_REDIS_URL` 없음. 기본(db)에서는 걸리지 않는다. `memory` 는 `DEBUG` 가 아니거나 다중 프로세스(`WEB_CONCURRENCY`·`gunicorn -w 4`·`python -m gunicorn -w4` 등)가 감지되면 시작 때 거절한다.
- **리프레시 회전·유예·회전 되돌림**:
  - 회전(조회·사용 표시·후속 발급)이 포트의 한 호출 `rotate` 가 되었다. 같은 토큰으로 동시에 오면 하나만 성공하고, `REFRESH_REUSE_GRACE` 안의 재생은 그 패밀리의 클라이언트가 낼 때만 같은 후속 토큰을 받는다. 그 밖의 재사용은 패밀리를 폐기한다(`auth.token.reuse_detected`, 기록은 호출 쪽이 남긴다).
  - **백엔드마다 다른 동작**: db 는 회전이 토큰 요청의 DB 트랜잭션 안(`SELECT … FOR UPDATE`, 토큰·패밀리·클라이언트·사용자·테넌트 다섯 행 — 전과 같은 범위·순서)이라 트랜잭션이 되돌린다. redis 는 Lua 한 번으로 원자 회전하고 쓴 토큰·패밀리·색인 집합의 TTL 을 후속 토큰 수명까지 늘린다(30일을 넘겨 사는 패밀리도 비밀번호 변경·비활성·grant 회수가 폐기한다). memory 는 프로세스 사전과 프로세스 잠금. redis·memory 의 회전은 DB 트랜잭션 밖에서 바로 반영되고, redis 의 `revoke_matching`(비밀번호 변경·grant 회수)은 DB 롤백과 함께 되돌려지지 않는다(안전한 쪽).
  - **회전 되돌림과 4xx 정책**: 회전한 뒤 응답 생성·커밋이 실패하거나 오류 응답(4xx·5xx)으로 끝나면 같은 리프레시 토큰으로 다시 시도할 수 있다. db 는 요청 트랜잭션을 롤백으로 표시해, redis·memory 는 `issuer.rotation_guard()` 가 `RefreshTokenStore.undo_rotation(token_hash, successor_hash, rotation_id)` 로 되돌린다 — **이 요청이 만든 회전만**(`Presentation.rotation_id` 표식 대조), **아직 아무도 후속을 받아 가지 않았을 때만**. 다른 요청이 유예 재생으로 후속을 받아 갔으면 되돌리지 않는다. 클라이언트 잘못의 4xx(`invalid_scope`·`invalid_target`·알 수 없는 토큰·클라이언트 불일치 등)는 회전보다 앞에서 끝나 되돌릴 것이 없다 — 되돌림은 클라이언트가 만들 수 있는 입력으로 닿지 않는다. 되돌리기 자체가 실패하면 원래 실패를 가리지 않고 로그만 남는다.
  - **새 보안 기록 `auth.token.rotation_undone`**: `meta.family`·`meta.reason`(`rotation_undone`)만 — 토큰 원문·해시는 없다. 감사·알림 규칙이 이벤트 종류를 열거하는 앱은 이 이름을 더한다(`spec/modules/auth.md` 이벤트 표).
- **동작 변화(db 에서도)**: ① 다른 클라이언트가 쓰지 않은 토큰을 내면 전에는 `check_client` 가, 이제는 포트가 거부한다(응답은 같은 400 `invalid_grant`). ② 회전한 뒤 오류 응답이면 토큰 요청의 트랜잭션을 롤백으로 표시해 회전을 되돌린다(전에는 회전이 커밋된 채 남았다). 키트 코드에서는 닿지 않는 길이다 — 회전 뒤에는 액세스 토큰 서명뿐이다.
- **공개 포트와 공개 API 추가**: 포트 타입 `RefreshTokenStore`(`start_family`·`lookup`·`find`·`rotate`·`undo_rotation`·`revoke_family`·`revoke_matching`·`client_pks_with_families`·`purge_expired`)·`DistributedLock`(`acquire`·`release`·`held`)·`KitCache`(`get`·`set`·`add`·`delete`·`incr`)와 값 타입 `FamilySpec`·`FamilyInfo`·`Presentation`·`Outcome`·`LockHandle`, 입구 함수 `sandcorp_kit.core.state.refresh_store()`·`distributed_lock()`·`kit_cache()`·`make_refresh_store`·`make_lock`·`make_cache`·`reset`, 오류 `StateBackendUnavailable`. 새 백엔드 구현은 `undo_rotation` 을 포함해 포트 메서드를 모두 가져야 한다. 앱이 이름 붙은 잠금이 필요하면 `distributed_lock()`(행이 있는 도메인 잠금은 지금처럼 `select_for_update`)을 쓴다.
- **휘발 상태 이관으로 바뀐 공개 이름**(`sandcorp_kit.auth.issuer`): `new_refresh_token(family, *, rotated_from)` 은 **없어졌다** → `start_refresh_family(...)`(패밀리와 첫 토큰을 한 번에)·`rotate_refresh_token(value, client)`. `_refresh_hash` 는 공개 `refresh_hash` 가 되었다. `find_refresh_token(value, client=None)` → `find_refresh_token(value, client)` — **`client` 필수**, 돌려주는 값이 `(RefreshToken 행, 재전송인가)` 에서 `(FamilyInfo, 재전송인가)` 로 바뀌었다(행·모델이 아니라 값 타입). 키트 밖에서 이 함수나 `RefreshToken`·`RefreshTokenFamily` 를 직접 만지던 앱 코드는 포트를 거치도록 바꾼다(모든 입구 — 토큰·회수 엔드포인트·비밀번호 변경 신호·`revoke_grants`·CIMD 정리 — 가 같은 포트를 지난다). JWKS 캐시 상태는 프로세스 변수에서 `KitCache` 로 옮겨졌다(시각은 코어 `now()`): db·memory 는 프로세스 안이라 지금과 같고 redis 는 프로세스가 나눈다. 시험이 `clear_jwks_caches()` 로 비우는 것은 공유 상태까지 지운다.
- **옮기지 않은 것**: 재발송 한도(`documents` 의 `code_sends`)·로그인 잠금(`LoginFailure`)은 행 갱신과 한 트랜잭션인 DB 열이라 그대로다. db 의 `KitCache` 는 새 표를 만들 수 없어 프로세스 안(memory 와 같은 구현)이다 — 프로세스가 나누는 캐시는 redis 뿐. 행 없는 잠금(PostgreSQL `pg_try_advisory_lock`·MySQL `GET_LOCK`)은 잠금마다 연결 하나를 쓰고 PgBouncer 트랜잭션 풀링에서는 쓸 수 없다(그때는 `{"lock": "redis"}`). redis 를 고르면 그 Redis 가 패밀리·JWKS 의 신뢰 경계다(인증·TLS·분리 — `spec/modules/core.md`). Redis Cluster·Sentinel 전용 처리와 기존 DB 데이터를 redis 로 옮기는 도구는 없다. 만료 정리(`purge_expired`)를 부르는 관리 명령은 여전히 없다.
- 시험 도구: `tests/state_backends.py`(백엔드 매개변수·`race`). CI 의 `postgres` 작업 하나에 Redis 컨테이너가 붙었고 `KIT_TEST_REDIS_URL` 이 없으면 redis 시험은 건너뛴다. 규약 정본은 `spec/modules/core.md` 「상태 백엔드」·`auth.md`.

## 0.7.1

기계 토큰(`client_credentials`)의 `sub` 가 `client:<client_id>` 꼴일 때 클라이언트로 보지 않던 결함을 고친 패치 판(#187). **0.6.2 와 같은 고침**이다(0.6 유지 브랜치 `release/django-0.6`). 마이그레이션·새 설정 키 없음.

### 올릴 때

- **동작 변화 — `AccessToken.is_client` 판정(#187)**: 인증 서버(자체 OAuth 서버)는 기계 토큰의 `sub` 를 `client:<client_id>` 로 내는데(`acct` = `machine`), 0.7.0 까지는 `sub == client_id` 일 때만 클라이언트로 봐서 이 토큰이 사람 토큰으로 처리되고 `FederatedSubject` 매핑이 없어 401(`unmapped_subject`)이 났다. 이제 `client_id` 클레임이 비지 않고 `sub` 가 `client:` + `client_id` **또는** `client_id` 와 같을 때만 클라이언트다(접두어 없는 `sub == client_id` 꼴은 RFC 9068 §2.2 를 따르는 다른 발급자를 위해 그대로 받는다). `client:` 로 시작해도 뒤 값이 `client_id` 와 다르면 사람 `sub` 로 보고, `acct` 클레임이 있는데 `machine` 이 아니면(`member` 등) 클라이언트가 아니다.
- **등록은 그대로**: `FederatedClient.client_id`(`kit_clients federated add <iss> <client_id> …` 의 `<client_id>`)에는 **접두어 없는** `client_id` 클레임 값을 적는다. `client:` 를 붙여 등록한 행이 있으면 판정과 맞지 않으니 접두어를 뗀다(조회는 토큰의 `client_id` 클레임으로 한다).
- 그런 발급자가 액세스 토큰 헤더 `typ` 을 `JWT` 로 내므로 `TRUSTED_ISSUERS[i]["typ"] = ["at+jwt", "JWT"]` 가 필요하다(이미 쓰고 있으면 그대로). 기계 토큰엔 테넌트 클레임이 없어 `X-Tenant` 헤더로 테넌트를 고른다.
- 0.6.x 를 쓰는 앱은 0.6.2 로 올린다. 0.6.2 에서 0.7.1 로 올릴 때 이 항목에 따로 할 일은 없다(0.7.0 의 업그레이드 주의는 그대로).

## 0.7.2

설정 OIDC 제공자가 `id_token_alg` 를 비우면 발견 문서를 보지 않고 RS256 으로 고정해 EdDSA 발급자 로그인이 실패하던 결함을 고치고(#205), 시험 도구 `FakeOidcIssuer` 에 EdDSA 서명을 더한 패치 판(#206). local·fake 저장소의 서명 주소를 절대 주소로 낼 설정도 더했다(#207). **0.6.3 과 같은 고침**이다(0.6 유지 브랜치 `release/django-0.6`). 마이그레이션 없음. 새 설정 키는 `STORAGE.PUBLIC_BASE_URL` 하나(선택)다.

### 올릴 때

- **동작 변화 — `id_token_alg` 를 비운 설정(#205)**: 이제 발견 문서의 `id_token_signing_alg_values_supported` 를 따른다. `RS256` 을 광고하면(광고 순서와 상관없이) 지금처럼 `RS256`, `RS256` 없이 `EdDSA` 를 광고하면 `EdDSA` 다. `id_token_alg` 를 설정한 앱은 바뀌지 않는다.
- **겹치는 값 없음**: 목록에 `RS256`·`EdDSA` 가 둘 다 없으면(빈 목록·목록 아닌 값 포함) 로그인 시작·콜백이 400 `social_login_failed`(`reason: discovery`)다. 보안 기록 `meta.detail` = `no_common_id_token_alg`, 광고 목록은 경고 로그에 남는다. 기동 검사는 발견 문서를 받지 않으므로 이 경우를 잡지 못한다.
- **발견 문서에 필드가 없을 때**: OIDC Discovery 는 REQUIRED 지만, 지금 로그인되던 발급자를 막지 않으려고 `RS256` 으로 두고 경고 로그를 남긴다. 다른 알고리즘으로 서명하는 발급자면 `id_token_alg` 를 적는다.
- **설정과 발견 문서가 어긋날 때**: 설정값만 쓰고(동작 그대로), 발견 문서를 받았는데 그 목록에 설정값이 없으면 경고 로그(`sandcorp_kit.auth.social`)를 남긴다.
- **발견 문서를 받지 않는 설정은 그대로**: `authorize_url`·`token_url`·`jwks_uri` 셋을 다 준 제공자는 지금처럼 발견 문서를 받지 않아 `id_token_alg` 를 비우면 `RS256` 이다. EdDSA 발급자면 `id_token_alg: "EdDSA"` 를 적는다.
- **시험 도구(#206)**: `sandcorp_kit.auth.testing.FakeOidcIssuer(..., id_token_alg="EdDSA")`(기본 `"RS256"`). Ed25519 시험 전용 고정 키(`fixed_ed25519_pem`)로 ID 토큰을 서명하고, JWKS 가 그 공개키를, 발견 문서의 `id_token_signing_alg_values_supported` 가 그 값을 낸다. 기존 `tamper["id_token_alg"]` 는 그대로다(`"EdDSA"` 는 JWKS 에 없는 일회용 키 — 거부 시험용).
- **공개 API 추가**: `sandcorp_kit.auth.discovery.Discovery.id_token_algs`(`tuple[str, ...] | None`, 기본 `None`).
- **새 설정 키 `SANDCORP_KIT["STORAGE"]["PUBLIC_BASE_URL"]`(#207, 선택)**: local·fake 어댑터의 서명 PUT·읽기 주소(`begin_upload` 의 `upload.url`, `download_url`)는 상대 경로라 브라우저 밖의 클라이언트(봇·도구 호출)가 그대로 쓸 수 없었다. `https://example.test` 처럼 적으면 절대 주소로 낸다. 없거나 비우면 지금처럼 상대 주소다. 요청의 `Host` 머리에서 만들지 않는다. `s3` 는 원래 절대 주소라 영향이 없다.
- **받는 값**: https origin(host 와 port)만. 끝의 `/` 하나는 떼고 쓴다. http(`DEBUG` 의 localhost 포함)·경로·쿼리·fragment·계정이 붙은 값은 기동 검사 `kit_storage.E001`(Error)이고, 서명할 때도 `KitConfigError` 다. 개발 서버에서는 비워 둔다. 하위 경로 배포의 접두어는 지금처럼 URL 설정·`FORCE_SCRIPT_NAME` 이 낸다.
- **서명은 그대로**: 기준 주소는 서명 대상이 아니다. 설정을 켜거나 바꿔도 이미 낸 주소는 만료까지 통한다.
- 0.7.1 에서 올릴 때 위 항목 말고 따로 할 일은 없다. 규약 정본은 `spec/modules/auth.md`(「설정 OIDC 제공자」)·`storage.md`(「서명 주소의 기준 주소」).
- 0.6.x 를 쓰는 앱은 0.6.3 으로 올린다. 0.6.3 에서 0.7.2 로 올릴 때 이 항목에 따로 할 일은 없다(0.7.0 의 업그레이드 주의는 그대로).

## 0.7.3

자원 서버가 청할 스코프를 알리지 않아 MCP 클라이언트의 OAuth 로그인이 실패할 수 있던 결함을 고치고, 외부 발급자의 사람 토큰을 요청마다 검사하는 설정을 더한 패치 판(#210). **0.6.4 와 같은 고침**이다(0.6 유지 브랜치 `release/django-0.6`). 마이그레이션 없음. 새 설정 키는 `AUTH.TRUSTED_ISSUERS[i].scopes_supported` 와 `AUTH.ALLOW_FEDERATED_USER` 둘(선택)이다.

### 올릴 때

- **동작 변화 — 보호 자원 메타데이터·401**: 키트 인가 서버의 자원(`RESOURCES`)은 `AUTH["SCOPES"]` 가 있으면 이제 `scopes_supported` 를 내고, 그 자원의 401 `WWW-Authenticate` 에 `scope="…"` 가 붙는다. 헤더 문자열 전체를 비교하는 앱 시험은 고친다.
- **신뢰 발급자의 자원**: `TRUSTED_ISSUERS[i]["scopes_supported"]` 에 발급자 쪽 바깥 이름을 적으면 같은 두 자리에 싣는다. 없으면 지금처럼 싣지 않는다. 이름에 공백·따옴표·역슬래시·비 ASCII 가 있으면 `kit_auth.E011`.
- **한 경로를 여러 발급자가 같이 쓸 때**: 목록은 합집합이다. 발급자마다 이름이 다르면 클라이언트가 전체를 한 인가 서버에 청해 `invalid_scope` 를 받을 수 있으니 자원을 나누거나 이름을 맞춘다.
- **CIMD 를 켠 키트 인가 서버**: 클라이언트에게 허용되지 않은 스코프가 하나라도 섞인 요청은 거부된다. CIMD 클라이언트가 알린 목록을 통째로 청하므로 `CIMD_SCOPES` 가 `SCOPES` 보다 좁으면 `invalid_scope` 가 날 수 있다.
- **동작 변화 — 403 `insufficient_scope` 챌린지(MCP)**: `scope_map` 이나 `scopes_supported` 가 있는 발급자의 토큰에는 키트 스코프 이름 대신 발급자 이름(요구 스코프를 덮는 가장 좁은 것 하나)을 싣고, 하나로 못 정하면 `scope=` 를 싣지 않는다. 본문 `data.scope` 는 그대로다.
- **`AUTH["ALLOW_FEDERATED_USER"]`**(`access -> bool`): 외부 발급자의 사람 토큰마다 부른다. `True` 만 들이고 그 밖의 값·예외·못 불러오는 경로는 403 `forbidden`(보안 기록 `auth.federated.refused`)이다. 가입 정책보다 먼저 불린다. 클라이언트 토큰과 키트 자신의 토큰은 묻지 않는다. 없으면 지금처럼 동작한다. 못 불러오는 경로는 `kit_auth.E012`.
- **PRM 경로의 뒤 슬래시**: `/.well-known/oauth-protected-resource/` 도 경로 없는 자원의 응답을 낸다.
- **임시 덮개 정리**: 앱이 메타데이터를 먼저 잡아 `scopes_supported` 를 더했거나, 거부용 미들웨어를 `BearerMiddleware` 뒤에 뒀다면 설정으로 옮기고 지운다.
- 0.7.2 에서 올릴 때 위 항목 말고 따로 할 일은 없다. 규약 정본은 `spec/modules/auth.md`(「보호 자원 메타데이터」·「주체」).
- 0.6.x 를 쓰는 앱은 0.6.4 로 올린다. 0.6.4 에서 0.7.3 으로 올릴 때 이 항목에 따로 할 일은 없다(0.7.0 의 업그레이드 주의는 그대로).

## 0.7.4

키트 인가 서버에 붙는 CIMD 클라이언트가 보호 자원 메타데이터가 알린 스코프를 청하면 `invalid_scope` 로 로그인이 안 되던 결함과, 403 본문의 스코프 이름이 헤더와 다르던 결함을 고친 패치 판(#214·#215). **0.6.5 와 같은 고침**이다(0.6 유지 브랜치 `release/django-0.6`). 마이그레이션·새 설정 키 없음.

### 올릴 때

- **동작 변화 — CIMD 클라이언트의 authorize**: 청한 스코프 가운데 `CIMD_SCOPES`(+`openid`)에 있는 것만 발급한다(RFC 6749 3.3). 겹치는 것이 없을 때만 `invalid_scope` 다. 동의 화면·토큰 응답 `scope` 도 줄인 목록이고, 줄였으면 감사 `auth.scope.narrowed` 가 남는다. 등록한 클라이언트는 지금처럼 통째로 거부한다. `CIMD_SCOPES` 를 `SCOPES` 만큼 넓혀 둔 임시 설정은 되돌린다.
- **새 점검 `kit_auth.E013`**: `AUTH["SCOPES"]` 가 목록이 아니거나(문자열 하나) 원소에 공백·따옴표·역슬래시·비 ASCII 가 있으면 기동 검사가 실패한다. 올리기 전에 `manage.py check` 로 본다.
- **동작 변화 — MCP 403 `data.scope`**: `scope_map` 이나 `scopes_supported` 가 있는 발급자의 토큰에는 헤더와 같은 발급자 이름을 싣고, 하나로 못 정하면 `scope` 키가 없다. 본문에서 키트 이름을 읽던 코드는 고친다.
- **동작 변화 — REST 403 문장**: 같은 규칙이다(`<발급자 이름> 스코프가 없다`, 못 정하면 `스코프가 없다`). 앱이 `deny(message=…)` 로 지은 문장, 세션·키트 토큰은 그대로다.
- **`PRINCIPAL_RESOLVER`**: `BearerMiddleware` 가 검증한 토큰이 요청에 있으면 403 헤더·본문이 그 발급자의 이름을 싣는다.
- **`register_issuer` 로 넣은 issuer**: 헤더에 실을 수 없는 이름은 메타데이터·401·403 에서 빠진다.
- `scope` 없이 온 authorize 요청은 500 대신 `invalid_scope` 다.
- 0.7.3 에서 올릴 때 위 항목 말고 따로 할 일은 없다. 규약 정본은 `spec/modules/auth.md`(「보호 자원 메타데이터」·「CIMD」)·`mcp.md`(「스코프」).
- 0.6.x 를 쓰는 앱은 0.6.5 로 올린다. 0.6.5 에서 0.7.4 로 올릴 때 이 항목에 따로 할 일은 없다(0.7.0 의 업그레이드 주의는 그대로).

## 0.7.5

`AUTH["CIMD_SCOPES"]` 를 목록이 아닌 문자열로 쓰면 글자 목록으로 펼쳐져 CIMD 클라이언트의 `scope=*` 가 통과하던 결함과 갱신이 허용 목록에서 빠진 옛 스코프를 다시 내던 결함(#221), OIDC·MCP·저장소 설정 검사의 사소한 항목(#221·#211)을 고친 패치 판. **0.6.6 과 같은 고침**이다(0.6 유지 브랜치 `release/django-0.6`). 마이그레이션·새 설정 키 없음.

### 올릴 때

- **새 점검 `kit_auth.E014`**: `AUTH["CIMD_SCOPES"]` 가 목록이 아니거나(문자열 하나·객체·`None`) 원소가 스코프 패턴(`<자원>.<동작>`·`<자원>.*`·`*`)도 `openid` 도 아니면 기동 검사가 실패한다. `CIMD` 를 끈 앱도 검사한다. 올리기 전에 `manage.py check` 로 본다.
- **문자열로 써 두었던 앱**: CIMD 클라이언트에게 `*` 를 비롯해 설정보다 넓은 스코프가 나갔을 수 있다. 설정을 목록으로 고치면 리프레시 토큰은 다음 갱신에서 줄거나 거부된다(아래). 이미 낸 액세스 토큰은 만료(10분)까지 통하고 동의 기록은 남으니, 곧바로 끊으려면 CIMD 클라이언트의 grant 를 회수한다 — `OAuthClient.objects.exclude(metadata_url="")` 의 각 `client` 에 `sandcorp_kit.auth.issuer.revoke_grants(reason="cimd_scopes_fix", client=client)`.
- **동작 변화 — 런타임**: 점검을 건너뛰어도 목록이 아닌 `CIMD_SCOPES` 는 빈 목록이고, 목록 안의 그 꼴이 아닌 원소는 버린다. CIMD 클라이언트의 허용 스코프는 문서 캐시 동안에도 지금 설정을 따른다.
- **동작 변화 — 리프레시 갱신**: 갱신마다 클라이언트의 지금 허용 목록(+`openid`)으로 스코프를 거른다. CIMD 클라이언트와 등록한 클라이언트(`allowed_scopes` 를 줄인 경우) 모두다. 남는 것이 없으면 `invalid_grant` 이고, 줄었으면 줄인 값이 grant 에 남아 허용 목록을 다시 넓혀도 돌아오지 않으며 감사 `auth.scope.narrowed` 가 남는다. 비교는 authorize 와 같이 글자 그대로라, 허용 목록의 `booking.read` 를 `booking.*` 로 바꾸면 `booking.read` grant 는 남지 않는다.
- **`kit_clients allow-scope`**: CIMD 행에는 거부한다(다음 요청이 `CIMD_SCOPES` 로 되돌리던 것이다).
- **새 경고 `kit_auth.W008`**: `authorization_server` 모드에서 `CIMD` 를 켰는데 `AUTH["SCOPES"]` 가 비면 알린다. 그 앱에서 `scope` 없이 온 authorize 요청은 지금처럼 `invalid_scope` 다 — `SCOPES` 를 적는다.
- **동작 변화 — MCP 도구 안 `require` 거부 문장**: `scope_map` 이나 `scopes_supported` 가 있는 발급자의 토큰에는 발급자 쪽 이름을 쓴다(403 본문과 같은 규칙). 앱이 지은 문장은 그대로다.
- **동작 변화 — `STORAGE.PUBLIC_BASE_URL`**: 앞 판이 받던 다음 값은 이제 `kit_storage.E001` 이다: 앞에 0 이 붙은 port, port `0`, 빈 라벨(`a..test`), `-` 로 시작하거나 끝나는 라벨, 64자 이상 라벨, 대괄호 안에 IPv6 가 아닌 값.
- **OIDC `PROVIDERS[이름]["id_token_alg"]`**: `None` 과 빈 문자열은 「비움」이고, 문자열이 아닌 값은 점검(`kit_auth.E010`)과 런타임이 모두 거부한다. 헤더 `alg` 가 어긋난 ID 토큰은 보안 기록 `detail=alg_mismatch` 와 경고 로그를 남긴다(지원하지 않는 alg 면 그렇게 적는다). 발견 문서에 관한 경고는 문서를 받을 때마다 한 번만 남는다.
- 0.7.4 에서 올릴 때 위 항목 말고 따로 할 일은 없다. 규약 정본은 `spec/modules/auth.md`(「CIMD」·「ID 토큰 알고리즘」)·`mcp.md`·`storage.md`.
- 0.6.x 를 쓰는 앱은 0.6.6 으로 올린다. 0.6.6 에서 0.7.5 로 올릴 때 이 항목에 따로 할 일은 없다(0.7.0 의 업그레이드 주의는 그대로).

## 0.7.6

- **`audit/chain.py` `_lock_head`**: 머리가 있는 사슬에 한 칸 붙이는 질의가 넷에서 셋이 된다(PostgreSQL·SQLite — 잠그지 않고 있는지 보던 존재 확인을 뺐다). 머리가 없을 때는 먼저 넣은 뒤 잠그는 것이 그대로고, MySQL 은 틈 잠금 때문에 지금까지처럼 존재 확인을 먼저 한다. 사슬 이름·칸 번호·해시·동시 호출 의미는 그대로다(`spec/modules/audit.md` 「붙이기」).
- **데모(`example/public/memory.py`) 회수 고침**: 「아직 돈 적 없음」을 `0.0` 이 아니라 `-inf` 로 둔다 — 단조 시계가 부팅 뒤 60초 안이면 첫 요청의 가짜 저장소 회수가 간격 미달로 건너뛰어졌다.
- 0.7.5 에서 올릴 때 이 항목에 따로 할 일은 없다(키트 안쪽 질의 수와 데모 고침뿐). 0.6.x 를 쓰는 앱은 0.6.6 으로 올린 뒤 0.7.6 으로 올리면 된다.

## 0.7.7

- **`core/checks.py` `check_error_codes`**: 앱 패키지 아래 모듈 이름 목록(`pkgutil.walk_packages`)을 패키지마다 한 번만 만들어 둔다(`functools.cache`). 점검이 돌 때마다 디스크를 훑던 것이 사라져 호출당 약 20ms → 0.1ms. 오류 코드 중복(E102) 판정·불러 보는 모듈 집합·건너뛰는 모듈은 그대로다.
- 0.7.6 에서 올릴 때 이 항목에 따로 할 일은 없다. 0.6.x 를 쓰는 앱은 0.6.6 으로 올린 뒤 0.7.7 으로 올리면 된다.

## 0.7.8

- **지원 PostgreSQL 은 15 이상**: PostgreSQL 14 는 커뮤니티 지원이 끝났다. PR 검사 행렬의 PostgreSQL 14 칸(Py 3.12 × Django 5.2)을 PostgreSQL 15 로 바꾸고, 임시 4분 PR 검사 예외를 모두 없앴다. 키트 코드에 PostgreSQL 14 를 위한 갈래나 판 검사는 없었다(지원 판 표기는 설계 명세의 지원 행렬 한 곳이었다).
- 올릴 때: **PostgreSQL 14 지원 끝, 15 이상 필요**(Django 5.2·6.0 자체는 14 도 받지만 키트는 시험하지 않는다). 0.6.x 에서 올릴 때 이 항목에 따로 할 일은 없다 — 0.6.x 를 쓰는 앱은 0.6.6 으로 올린 뒤 0.7.8 로 올리면 된다.

## 0.8.0

- **새 모듈 `kit_commerce`(M15 상품·옵션·주문 1판)**: 상품·옵션 SKU, 재고 기록(변동 장부·운영자 조정), 장바구니(`/kit/commerce/cart`), 주문 전이표와 취소·이행·조회, M9 결제 연결(`order_ref = "ord:<id>"`), 환불 정책 훅, 판매 채널 Slot(`commerce.channel`)과 `fake` 어댑터. 규약 정본은 `spec/modules/commerce.md`, 사건은 `spec/events.md`.
- **경계만 있다(이 판에 없음)**: 쿠폰, 배송비, 구독. 자동 환불·게스트 장바구니·실제 채널 어댑터도 없다.
- **M9 변경 — 환불 정책 훅(`payments/policy.py`)**: `@refund_policy("<이름>")` 으로 등록한 `(payment, amount) -> None` 을 `request_refund` 가 새 환불을 예약하기 전에, 결제 행을 잠근 같은 트랜잭션 안에서 부른다(같은 멱등 키의 재요청에는 부르지 않는다). 정책이 예외를 던지면 예약도 PG 호출도 없다. 정책을 등록하지 않은 앱은 동작이 그대로다.
- **M9 변경 — 알 수 없는(`unknown`) 환불의 운영 알림**: 재조회에서 24시간 넘게 `unknown` 인 환불은 결제 상태와 무관하게(결제가 `paid` 여도) 알린다. 앞서는 결제가 미확정일 때만 알렸다.
- **마이그레이션**: `kit_commerce` 0001–0005 가 새로 생긴다. 다른 앱의 마이그레이션은 바뀌지 않는다.
- **데모**: `demo_seed` 가 상품(교재·볼펜)과 재고를 만들고 `DEMO_MODE` 에서 `commerce.channel` `market` 을 `fake` 로 묶는다. 화면 상품·장바구니·내 주문(`example/web`).
- 올릴 때: 0.7.8 에서 올리면 `migrate` 를 돌린다. `commerce` 를 쓰지 않는 앱은 다른 할 일이 없다 — M9 의 두 변경은 위 줄 그대로다.

## 0.9.0

새 모듈 둘: `kit_inquiry`(M16 문의함, #290)와 `kit_usage`(M17 사용량·한도, #291). 규약 정본은 `spec/modules/inquiry.md`·`spec/modules/usage.md`.

### M16 문의함 (`kit_inquiry`)

- **새 모듈 `kit_inquiry`(M16 문의함)**: 익명·회원 문의 접수(이름·이메일·전화·본문을 봉인해 저장), honeypot 과 IP 시도 표(`SubmitAttempt`)로 스팸 제한, 처리 표시·닫기와 사건(`inquiry.received`·`answered`·`closed`), 접수 알림과 메일 답장(`reply`, 멱등 키), 직원 목록·상세(마스킹·접속기록 `view`)·본문 원문 열람(`reveal`), Django admin `InquiryAdmin`, 보관(`inquiry.keep`), 옛 앱 이전 길(`import_record`). 규약 정본은 `spec/modules/inquiry.md`, HTTP 는 `spec/openapi/inquiry.yaml`.
- **복호 실패를 견디는 봉인 필드**: `EncryptedField(on_failure="unreadable")` — 키를 잃은 값은 `Unreadable` 표지로 읽히고, 그 행을 다시 저장해도 원본 암호문이 그대로 남는다. 기본 `raise` 는 그대로다.
- **커스텀 `PiiPolicy` 를 만든 앱(호환)**: `on_read` 가 키워드 `target_id`(기본 `""`)를 받으면 상세 조회의 접속기록이 대상 행을 싣는다. 받지 않는 옛 서명은 그대로 돈다(정책을 등록할 때 서명을 한 번 보고, `target_id` 없이 부른다). 고칠 것은 없다. 키트의 privacy 정책은 이미 받는다.
- **`body` 는 키트 전체의 개인정보 이름**이 됐다(`kit_inquiry` 를 설치하면): 문의 본문이 개인정보 종류 `text` 로 표시되어, 로그·감사 메타·AI 변수·입력 정리가 이름이 `body` 인 값을 모두 `***` 로 가린다(`name` 과 같은 규칙 — 다른 앱의 `body` 열도 포함). 자유 서술을 `body` 라는 이름으로 AI 변수에 넘기던 앱은 다른 이름(`message` 등)으로 바꾼다. 문의함을 설치하지 않으면 그대로다.
- **새 HTTP 상세**: `GET /kit/inquiry/<id>` — 열람 기록 `view`(대상 id 포함). 목록 `GET /kit/inquiry/` 와 같은 마스킹이다.
- **`INQUIRY["RETENTION"]`**: 보관 기간(기본 `1y`).
- **`inquiry.retention.LINKS`**: 문의의 사본·파생물을 다른 표에 두는 앱이 파기 연결을 등록하는 Registry(앱 `ready()` 에서만 등록). 사본을 만드는 변경과 파기 연결은 한 쌍으로 두고, 복사 시험과 파기 시험을 함께 둔다(견본: 데모 `booking/inquiries.py` 의 `kit_copies` 와 `example/tests/test_inquiry_adapter.py`). 더하지 않은 사본은 문의가 지워져도 남는다.
- **`ai.actions.version_of`**: 봉인한 열(`EncryptedField`)은 풀어 쓴 값으로 판을 만든다. 앞서는 봉인할 때마다 달라지는 직렬화 값으로 해시를 만들어, 봉인 열이 있는 행을 대상으로 한 제안이 승인 뒤 항상 `target_changed` 가 됐다. 봉인 열이 없는 대상의 판은 그대로다.
- **운영 점검(`kit_check --deploy`)**: `inquiry_allow_atomic`(운영에서 `LIMIT.ALLOW_ATOMIC` 참 = 오류)·`inquiry_limit`·`inquiry_kinds`·`inquiry_notify`·`inquiry_template`(테넌트마다 템플릿 있는지 — DB 를 읽는다)는 오류, `inquiry_trusted_proxies`(`AUDIT["TRUSTED_PROXIES"]` 가 비면 프록시 뒤에서 모든 방문자가 한 IP 로 셈된다)는 경고다. 문의함을 쓰지 않는 앱의 결과는 그대로다.
- **마이그레이션**: `kit_inquiry` 0001–0003 이 새로 생긴다(다른 키트 앱은 바뀌지 않는다). 시험 앱 `tests.kit_testapp` 0001 은 시험에서만 쓴다. 데모 `booking` 0017(옛 문의 표 `LegacyInquiry`).
- **데모**: 문의 접수 폼(honeypot 칸)·직원 목록·처리 표시, AI 답장 초안(`booking/inquiries.py` — 사유를 적어 본문을 열고 다른 직원이 승인하면 모듈 `reply` 로 메일)과 시나리오 시험 12번(`example/tests/test_inquiry_scenario.py`).

### M17 사용량·한도 (`kit_usage`)

규약 정본은 `spec/modules/usage.md`·`spec/modules/ai.md` 「M17 합침」·`spec/events.md` 「사용량 신호」.

- **새 모듈 `kit_usage`**: LLM·API 호출을 KST 일 버킷(`UsageBucket`, 보고용)에 쌓고(`usage.record` — 관측만, 한도를 막지 않는다) 한도 규칙의 카운터(`UsageCounter`, 한도 정본)로 막는다. 규칙은 (범위, 측정값, 창) — 범위 `tenant`·`user`·`subject`·`model`·`key:<이름>`, 측정값 `requests`·`tokens`·`cost_usd`, 창 분·일·월·누적 — 에 모드(`hard`·`soft`)와 입구(`http`·`call`)를 붙여 코드(`declare`)와 `USAGE["RULES"]` 로 선언한다. 비용은 USD 로 저장하고(마이크로달러 정수 카운터) 원화는 `USAGE["DISPLAY_KRW_PER_USD"]` 로 표시할 때만 곱한다. 마이그레이션 `kit_usage.0001_initial`(ai 데이터 이전은 `kit_ai` 쪽 `0007_usage_from_ai` 다 — `kit_usage` 는 `kit_ai` 에 기대지 않는다).
- **입구**: HTTP `UsageGuardMiddleware`(경로 표 `USAGE["HTTP"]["ROUTES"]`)·`@usage_limited(call_type)`·MCP 도구·`usage.check`·`usage.record`·`usage.reserve`/`settle`/`release`·ai 호출(`ai.service.run`). 초과는 429 `usage_limit_exceeded` + `Retry-After`. 캐시 길(`REQUESTS_BACKEND="cache"`)에서 캐시가 죽으면 hard 규칙은 닫히고(503 `usage_unavailable`, DB 로 대신하지 않는다) soft 는 통과한다.
- **비용 한도는 예약으로만**: `usage.reserve`(상한을 잡음)→`settle`(실제로 확정)/`release`(돌려줌). 정산이 오지 않으면 시한(기본 15분) 뒤 `kit_usage expire`(주기 작업 `usage.expire`)가 예약액으로 확정한다. 지난 카운터 행은 `usage.prune` 이 지운다. `kit_jobs` 를 쓰면 `jobs.py` 가 자동 등록되고, 쓰지 않는 앱은 cron 으로 `manage.py kit_usage expire`·`prune` 을 돌린다.
- **테넌트별 값**: `UsageLimit` 과 `PUT /kit/usage/limits/<규칙>`·`kit_usage limit set` — 사람(스코프 `usage.manage`)과 관리 명령만 쓰고 AI 주체는 거부, 감사가 한 행 남는다. 조회 `GET /kit/usage/summary`·`GET /kit/usage/limits`(스코프 `usage.read`), soft 경보는 신호 `usage.limit.warned`·`usage.limit.changed`·`usage.reservation.expired`.
- **ai 합침**: 월 예산이 `AiBudget`(원화)에서 규칙 `ai.monthly.cost`(USD 마이크로달러)로 옮겨 갔다. `ai.service.run` 이 제공자 호출 앞에 `reserve`, 뒤에 `settle`(응답을 잃으면 예약액, 요청이 나가지 않았으면 `release`)를 한다. `AiRun.cost_krw`·`reserved_krw`·`AiBudget` 은 모델에서 빠지고 `AiRun.cost_usd`·`usage_reservation` 이 생긴다. 주기 작업 `ai.settle_stale` 은 없어지고 `usage.expire` 와 신호 구독(`budget.expire_run`)이 갈음한다. `AiRun`·`GET /kit/ai/budget` 응답은 `*_usd` 가 정본이고 `*_krw` 는 `DISPLAY_KRW_PER_USD` 가 있을 때만 표시용으로 나온다. 마이그레이션 `kit_ai.0006_usage_link`·`0007_usage_from_ai`·`0008_drop_krw`.
- **선택 어댑터와 운영 도구**(extras `[usage]` — 추가 의존 없음, 키트 전송기만 쓴다): Slot `usage.price_source`(`litellm`·`fake`)·`usage.exporter`(`langfuse` Outbox·`prometheus` pull `GET /kit/usage/metrics`·`fake`), 스코프 `usage.metrics`, 명령 `kit_usage prices-diff`(원천과 단가표 대조 — 표는 고치지 않는다)·`kit_usage recompute`(버킷 비용 다시 계산 — 기본 dry-run, `--apply` 만 쓴다), 앱의 옛 일 집계를 옮기는 `usage.import_buckets`. 어댑터를 깔지 않아도 모듈이 뜬다.
- **점검**: `kit_usage.E001`(규칙 선언)·`E002`(캐시 길)·`E003`(HTTP 경로 표)·`E004`(표시 환율), `kit_ai.E301`(옛 ai 월 예산 설정 키가 남음 — `migrate` 를 막는다)·`E302`(ai 를 쓰는데 `sandcorp_kit.usage` 없음). `kit_check` 가 `usage.*` 바인딩과 `ALLOW_FAKE` 를 본다.
- **데모**: `demo_seed` 가 지난 사흘의 사용량을 채운다. 시나리오 13(`example/tests/test_usage_scenario.py`)이 한 바퀴를 지난다.

### 올릴 때

- **`INSTALLED_APPS` 에 `sandcorp_kit.usage` 를 넣는다**(`kit_ai` 를 쓰는 앱은 필수 — 없으면 `kit_ai.E302`). `MIDDLEWARE` 에는 인증·테넌트 미들웨어 **뒤에** `sandcorp_kit.usage.middleware.UsageGuardMiddleware`(경로 표를 쓸 때), URL 에는 `usage_urls(current_principal)`(`/kit/usage/…`)를 단다. 규칙은 앱의 `usage.py` 에서 `declare(...)` 로 선언하고, 값·단가·시간대는 `SANDCORP_KIT["USAGE"]`(`TZ`·`PRICES`·`RULES`·`HTTP`) 에 둔다. 사람 역할에 `usage.read`·`usage.manage`(·`usage.metrics`)를 준다.
- **옛 ai 설정 키를 옮긴다**: `AI["MONTHLY_LIMIT_KRW"]` → 규칙 `ai.monthly.cost` 의 `USAGE["RULES"]` 값(마이크로달러, 옛 원화 ÷ 환율 올림), `AI["PRICES"]` → `USAGE["PRICES"]`, `AI["BUDGET_TZ"]` → `USAGE["TZ"]`, `AI["KRW_PER_USD"]` → `USAGE["MIGRATE_KRW_PER_USD"]`(이전 때만). 옛 키가 남아 있으면 `kit_ai.E301` 이 `migrate` 를 막는다.
- **원화 표시가 필요하면** `USAGE["DISPLAY_KRW_PER_USD"]` 를 둔다(저장·한도·이전 비율과 별개).
- **분 창 요청 수를 캐시 길로 세려면**(`REQUESTS_BACKEND="cache"`) 상태 백엔드를 redis 로 둔다(`KIT_STATE_BACKEND="redis"` 또는 `KIT_STATE_BACKENDS={"cache": "redis"}` — 프로세스 안 `memory` 는 `DEBUG` 에서만 받는다, `kit_usage.E002`). 포트 `KitCache` 에 `incr_within(key, ttl, by, limit)`(한도 이하일 때만 증가, 넘으면 `None`)가 더해졌다 — 직접 만든 `KitCache` 구현은 이 메서드를 채운다(Redis 는 Lua 한 번). 예약의 캐시 길이 이것으로 판정해 보상 감소가 없다.
- **주기 작업을 켠다**: `kit_jobs` 를 쓰면 워커(`kit_worker`)가 `usage.expire`(5분마다)·`usage.prune`(매일 새벽)을 돈다. 안 쓰면 cron 으로 `manage.py kit_usage expire`·`prune`.
- **ai 월 예산 이전(원화→USD) — 멈춘 배포 전용, 이 순서로**:
  1. 옛 코드의 쓰기를 멈춘다(ai 호출·옛 `ai.settle_stale` 워커 포함).
  2. 옛 pending `AiRun` 을 정산·만료로 배출한다.
  3. 쓰기 정지를 유지한 채 DB 덤프를 뜬다.
  4. `SANDCORP_KIT["USAGE"]["MIGRATE_KRW_PER_USD"]` 를 정해(100 이상, 소수 6자리까지 — 밑이면 `migrate` 가 쓰기 전에 `KitConfigError`) 넣고 `migrate`(`kit_ai.0007_usage_from_ai` → `kit_ai.0008_drop_krw`).
  5. 새 코드를 띄운다.
- **롤링 배포는 지원하지 않는다**: 옛 코드가 도는 채로 `migrate` 하면 옛 writer 의 쓰기가 이전 뒤에 섞여 이전을 믿을 수 없다 — `kit_ai.0008` 가드가 지문으로 잡는다. 가드가 걸려 이전이 `aborted` 로 멈추면 자동 복구는 없다: 쓰기를 멈춘 채 3 번의 덤프로 되돌려 처음부터 다시 한다.
- 마이그레이션 되돌림은 비상 길이고 정본 복구는 DB 덤프다. 저장된 비율로 원화 값을 근사 복원한다(큰 쪽으로 올림) — 되돌렸다 다시 앞으로 돌리면 **왕복마다 행당 최대 1 마이크로달러** 올림 오차가 난다. 열린 `ai.*` 예약이 있으면 `kit_usage expire` 로 비운 뒤 한다.
- 올릴 때, 문의함을 쓰는 앱이 할 일:
  1. `INSTALLED_APPS` 에 `sandcorp_kit.inquiry`(와 `privacy`·`perm`·`audit`, 알림·답장이면 `notify`)를 넣는다.
  2. 설정 `SANDCORP_KIT["INQUIRY"]`: `KINDS`(필수), `LIMIT`(`WINDOW`·`MAX`), 필요하면 `REPLY_TEMPLATE`·`NOTIFY`(`TEMPLATE`·`TO`·`ADMIN_URL`)·`RETENTION`. `AUDIT["TRUSTED_PROXIES"]` 는 프록시 뒤라면 반드시 둔다.
  3. 역할에 스코프 `inquiry.read`·`inquiry.read_contact`·`inquiry.handle`·`privacy.reveal` 을 준다. 옛 표를 옮기면 `inquiry.import`.
  4. `migrate` 를 돌린다(`kit_inquiry` 0001–0003).
  5. 봉인 키(`KIT_ENCRYPTION_KEYS`)와 막대 색인 키(`KIT_BLIND_INDEX_KEY`)를 둔다. 키를 잃어도 목록은 깨지지 않고 표지로 보이지만 원문은 되살릴 수 없다.
  6. `kit_check --deploy` 가 오류 없이 끝나는지 본다.
- 문의함을 쓰지 않는 앱은 0.8.0 에서 올릴 때 따로 할 일이 없다(위 `PiiPolicy`·`body`·`version_of` 항목만 확인).

## 0.9.1

문의함(`kit_inquiry`): 이메일·전화 없이 연락처 원문만 있는 문의를 받는다(#295). 규약 정본은 `spec/modules/inquiry.md`.

- **연락처 원문 `Inquiry.contact`**: 봉인 열(`EncryptedField`, `on_failure="unreadable"`) — 이름·이메일·전화와 같은 `inquiry.read_contact` 칸이고 열람(`reveal`)에는 사유가 필수다. 목록·상세·MCP·admin 은 마스킹 값(`***`)만 내고, 검색·필터·정렬은 없다(`lookup_allowed` 에도 없다).
- **접수 규칙**: 이메일·전화·`contact` 중 하나 이상이면 받는다(셋 다 비면 이전과 같은 `email`·`phone` `required`). `contact` 만 오면 이메일·전화로 읽어 보고 읽히면 그 칸도 채우되 원문은 그대로 남긴다. 이메일·전화를 따로 준 값은 덮어쓰지 않는다. 길이 한도 200자(`too_long`, 봉인 전 평문 길이). 공개 접수 HTTP 본문에 `contact` 키가 늘어난다.
- **앱 이전 길**: `ImportedInquiry` 에 `contact`(기본 빈 문자열)가 늘어난다. 접수와 같은 규칙으로 검증한다.
- **메일 답장**: 이메일이 없는 문의의 `reply` 는 `Rejected`(`fields.email=["required"]`)이고 메일·상태 변화가 없다. 새 오류 코드는 없다.
- **마이그레이션**: `kit_inquiry` 0004(`contact` 열 추가, 되돌릴 수 있다). 데모 `booking` 0018(옛 문의 표 `LegacyInquiry.contact`).
- **데모**: 접수 폼에 연락처 칸, 직원 화면은 이메일이 없는 문의에 답장 단추 대신 「연락처 열기」(사유 필수).

### 올릴 때

- `manage.py migrate kit_inquiry`(0004 — 빈 열만 더한다. 기존 행은 `contact` 가 빈 문자열이다).
- 접수 폼·어댑터에서 연락처 원문을 받으려면 접수 본문과 `Submission`·`ImportedInquiry` 에 **`contact`** 필드로 넘긴다. 넘기지 않으면 이전과 같다.
- 연락처 원문을 직원이 보게 하려면 그 역할에 이미 있는 `inquiry.read_contact`(마스킹 값)와 `privacy.reveal`(원문, 사유 필수)을 쓴다 — 새 스코프는 없다.

## 0.10.0

키트의 HTTP 층을 django-ninja 연산으로 옮겼다(#302). HTTP 가 있는 15 모듈 전부(ai·audit·auth·commerce·core·documents·inquiry·mcp·notify·payments·perm·privacy·sheets·storage·usage, jobs 는 HTTP 가 없다)가 `router` 공장을 내고, 앱의 `NinjaAPI` 에 붙이면 `/api/docs` 에 요청·응답·오류 Schema 와 함께 뜬다. 경로·메서드·상태 코드·오류 형식·CSRF·권한은 아래에 적은 것 말고는 같다. 서비스 함수는 그대로다. 마이그레이션은 없다.

- 바탕: `core.api.install`·`kit_router`·`seal`, `core.reverse.kit_reverse`, 설정 `SANDCORP_KIT["URL_NAMESPACE"]`, 점검 `kit_core.E191`, extra `ninja = django-ninja>=1.7,<2`.
- `spec/openapi` 와 코드가 만드는 스키마를 PR 검사가 양방향으로 대조한다. 지금도 나가던 길·응답 가운데 빠져 있던 것을 `spec/openapi` 에 더했다.

### 깨지는 변경

옛 연결(`path(…, include(…_urls()))`)은 남기지 않았다.

| 지운 것 | 대신 |
|---|---|
| `include("sandcorp_kit.core.urls")`(`core.urls`)·`core.ops_http.ops_urls` | `core.http.health_router()`·`core.http.ops_router(principal_of)` |
| `audit.history.audit_urls` | `audit.http.router(principal_of)` |
| `perm.http.perm_urls`·`privacy.http.privacy_urls`·`ai.http.ai_urls`·`usage.http.usage_urls` | 각 모듈 `http.router(principal_of)` |
| `commerce.http.commerce_urls`·`payments.http.payments_urls`·`inquiry.http.inquiry_urls` | 각 모듈 `http.router(principal_of)` |
| `storage.http.storage_urls`·`sheets.http.import_urls` | `storage.http.router(principal_of)`·`sheets.http.router(principal_of)` |
| `documents.http.documents_urls`·`documents.sign_http.sign_urls` | `documents.http.router(principal_of)` 하나(서명 길 포함) |
| `auth.http.auth_urls`·`social_urls` | `auth.http.router()`·`auth.http.social_router()` |
| `auth.server.oauth_urls`·`auth.resource.resource_urls` | `auth.http.oauth_router()`·`auth.http.resource_router()` |
| `mcp.http.mcp_urls` | `mcp.http.router(route="mcp", asynchronous=False)` |
| `notify.webhooks.webhook_urls`·`payments.webhooks.webhook_urls` | `notify.http.webhook_router()`·`payments.http.webhook_router()` |

- 뷰 함수를 지웠다: `auth.http` 의 뷰(`login`·`password_reset` 등), `auth.server.jwks`·`server_metadata`·`userinfo`·`consents`·`consent_revoke`, `mcp.http.endpoint`·`async_endpoint`, `storage.http.object_view`, `notify.webhooks.solapi`, 결제 웹훅 뷰, `core.views` 의 `healthz`·`readyz`. 서비스 함수는 `payments.webhooks.receive`·`notify.webhooks.receive_solapi`·`auth.server.list_consents`·`revoke_own_consent`·`auth.resource.protected_resource_metadata` 다. 앱이 직접 쓰는 `sheets.export.export_response`·`template_response` 는 그대로다.
- 이름을 옮겼다: `core.views` 의 준비 판정(`readiness`·`ops_ready`·`outbox_max_lag`·`HEARTBEAT_WITHIN`) → `core.health`, `documents.http.document_json`·`documents.sign_http.request_json` → `documents.serialize`, `ai.http.proposal_json`·`action_label` → `ai.serialize`, `usage.http.krw` → `usage.values.krw`, `audit.history.PrincipalOf` → `core.api.PrincipalOf`.
- HTTP 를 내려면 extra `ninja` 가 있어야 한다(`auth`·`mcp`·`documents`·`sheets`·`privacy` 의 extra 와 함께).
- URL 이름 `kit-*` 는 같지만 API 네임스페이스(기본 `api-1.0.0`) 아래로 들어갔다 — `reverse("kit-…")` 는 `NoReverseMatch` 다.
- 응답 JSON 은 `NinjaAPI` 의 renderer 가 쓴다. 기본은 `Content-Type: application/json; charset=utf-8` 이고 성공 응답의 한글이 `\uXXXX` 로 나간다(JSON 값은 같다, 오류 본문은 원문 그대로). 원문 UTF-8 은 renderer 를 바꾼다(README 「HTTP」).
- `CsrfViewMiddleware` 가 없는 앱에서도, 면제로 정한 길 밖의 키트 길은 CSRF 가 걸린다.
- 키트 길의 Django `ValidationError`·`Http404`·`PermissionDenied` 는 core.yaml `Error`(400·404·403)로 나간다.
- 본문의 틀린 칸이 여럿이면 `fields` 에 모두 실릴 수 있다(문장은 첫 칸의 것). 422 는 나가지 않는다.
- `PUT /kit/usage/limits/{rule_key}` 는 인증을 본문보다 먼저 본다 — 익명이 틀린 본문을 보내면 400 이 아니라 401.
- 틀린 메서드의 405 `Allow`: `/kit/commerce/products` 는 `GET` → `GET, POST`, `/kit/documents/documents` 와 `/kit/documents/documents/<id>/sign-requests` 는 `GET` → `POST, GET`.
- `social_router()`(기본 `link=True`)는 옛 `social_urls()` 와 달리 `social/identities/`(목록·끊기)도 연다. `link=False` 는 `start/`·`callback/` 두 길뿐이다.
- 소셜 콜백 주소(`redirect_uri` 설정이 없을 때)와 저장소 서명 주소는 실제 마운트 위치를 따른다(`kit_reverse`). `storage.http.router` 를 두 곳에 마운트하고 `URL_NAMESPACE` 가 없으면 `ImproperlyConfigured`.
- `kit_payments webhook` 명령은 마운트가 여럿이면 `SANDCORP_KIT["URL_NAMESPACE"]` 를 요구한다. `kit_mcp.W003` 은 `/mcp`·`/mcp/async` 를 네임스페이스·마운트 후보마다 본다. 동기 MCP 길에서 코루틴 처리기를 만난 설정 오류 문장은 `router(asynchronous=True)` 를 가리킨다.
- `sheets.importing` 은 `kit_sheets` 앱 적재 때 읽는다.

### 올릴 때

1. 의존성에 `sandcorp-kit[ninja,…]` 를 쓴다.
2. `NinjaAPI` 를 만들고 `install(api)`(`sandcorp_kit.core.api`)를 부른다. 빠뜨리면 `check` 가 `kit_core.E191`.
3. 쓰던 모듈마다 `api.add_router(…)` — 접두와 인자는 README 「HTTP」 표. 소셜만 쓰던 앱은 `social_router(link=False)` 가 전과 같다.
4. 옛 `path(…, include(…_urls(…)))` 와 `include("sandcorp_kit.core.urls")` 를 지운다.
5. 뿌리에, 앱 URL 뒤에 마운트한다(`path("", api.urls)`) — 경로가 지금과 같다. 앱의 API 가 `api/` 아래에 있으면 `NinjaAPI(urls_namespace="kit")` 를 따로 만들어 뿌리에 붙인다. 접두 아래에 붙이면 `PROTECTED_PATHS`·사용량 경로 설정과 밖에 등록한 주소(웹훅 URL·OAuth `redirect_uri`·MCP `RESOURCE`·`.well-known`)도 바꾼다.
6. `reverse("kit-…")` 를 `core.reverse.kit_reverse("kit-…")` 로 바꾼다. 같은 Router 를 두 곳에 마운트하면 `SANDCORP_KIT["URL_NAMESPACE"]`.
7. 지우거나 옮긴 이름(위)을 import 하던 곳을 고친다.
8. 앱 `NinjaAPI` 의 전역 `auth`·`throttle` 은 키트 길에 상속되지 않는다. 전역 renderer·parser 는 걸리므로, 바꿔 쓰는 앱은 키트용 `NinjaAPI` 를 따로 만든다.

## 0.11.0

- 막은 멤버십을 되살리는 `perm.roles.enable_membership(principal, membership_id)`(#333). `disable_membership` 의 짝이고 같은 입구(`member.manage`, ② 자기 자신, ④ owner 멤버십은 owner 만)를 공유한다. 이름은 `auth.clients` 의 `disable_client`·`enable_client` 짝을 따랐다.
- `disabled` 를 `active` 로 되돌리고 감사 행 `perm.membership.enabled`(`changes.status`) 하나를 남긴다. `disabled` 가 아니면(이미 활성·초대 중) `disable_membership` 이 이미 꺼진 멤버십을 다루듯 그대로 돌려주고 감사 행이 없다. 되살린 다음 요청부터 테넌트 문지기를 지난다.
- HTTP: `POST /kit/perm/members/{id}/enable/`(`enableMembership`, `kit-perm-member-enable`). `spec/openapi/perm.yaml`·`spec/vectors/perm/roles.json`(`enable` 동작)에 더했다.

### 올릴 때

- 바꿀 것 없다. 앱이 직접 `Membership.status` 를 되돌리고 감사 행을 손으로 남기던 곳은 `enable_membership` 으로 바꾼다.

## 0.12.0

새 모듈 `kit_slack`(M18, `spec/modules/slack.md`) — 깨지는 변경 없음. 테넌트가 Slack 워크스페이스를 OAuth v2 로 연결하면 앱이 채널에 카드를 올리고 단추 눌림을 받아 처리한다.

- 설치·연결: `POST /kit/slack/install/`·`GET /kit/slack/oauth/callback/`·`POST /kit/slack/disconnect/`, 설치 줄 `SlackInstallation`(봇 토큰은 `EncryptedField`, 전이표 `connected`·`needs_reconnect`·`disconnected`, 테넌트당 살아 있는 설치 하나).
- 받기: `POST /kit/slack/interactivity/`·`POST /kit/slack/events/` — v0 서명(5분 창)이 인증이고 테넌트는 서명된 본문의 team 으로만 정한다. 3초 안에 답하고 일은 Outbox 로 넘긴다. 사람 잇기(`wrong_team`·`guest`·`no_member`·`ambiguous`)는 보안 기록과 누른 사람에게만 보이는 글.
- 보내기: `slack.post_card`·`slack.redraw`·`slack.refresh_channels`·`GET /kit/slack/channels/`, 카드 종류 등록 `register_card_kind`. 어댑터 Slot `slack.api`(`http`·`fake`).
- 토큰 무효: `invalid_auth` 또는 `app_uninstalled`·`tokens_revoked` 사건이 설치를 `needs_reconnect` 로 멈춘다. 설치 시각보다 앞선 사건은 `slack.stale_event` 로 무시한다.
- 운영: admin(읽기 전용 + `disconnect` 액션), `manage.py kit_slack status|disconnect`, 점검 `kit_slack.E001`·`E002`·`E003`.

### 올릴 때

- **쓰려면**(안 쓰면 바꿀 것 없다): `INSTALLED_APPS` 에 `"sandcorp_kit.slack"`(의존: core·audit·perm·privacy), extras `slack`(`sandcorp-kit[slack]`, httpx), `python manage.py migrate kit_slack`(0001–0003), 앱 URL 에서 `api.add_router("kit/slack/", slack_router(principal_of))`.
- **설정** `SANDCORP_KIT["SLACK"]`: `SIGNING_SECRET`·`REDIRECT_URI`(필수, 없으면 `kit_slack.E001`)·`RETURN_URL`·`SCOPES`·`STALE_AFTER`. `SLOTS["slack.api"] = "http"` 와 `ADAPTERS["slack.api"]["http"][<계정>]["OPTIONS"]` 의 `CLIENT_ID`·`CLIENT_SECRET`(없으면 `kit_slack.E002`) — 이 둘은 어댑터 계정 옵션 **한 자리**에만 둔다(`SLACK` 쪽에는 두지 않는다). 시험·데모는 `"fake"`.
- **Slack 앱 쪽 주소 셋**: Interactivity Request URL `https://<호스트>/kit/slack/interactivity/`, OAuth Redirect URL = `SLACK.REDIRECT_URI`(`https://<호스트>/kit/slack/oauth/callback/`), Event Subscriptions Request URL `https://<호스트>/kit/slack/events/` 에 봇 이벤트 `app_uninstalled`·`tokens_revoked` 를 구독한다. 봇 스코프는 `chat:write`·`users:read`·`users:read.email`·`channels:read`.
- 로컬 http 뿌리(검토용 가짜 Slack)를 쓰면 `API_BASE` 와 같은 출처를 `OUTBOUND.ALLOW` 에도 넣어야 관문이 통과시킨다.
- **카드 종류의 `handle` 은 DB 만 쓴다**: 처리기·감사·다시 그리기 줄 쌓기가 한 트랜잭션이라 뒤 단계 실패는 DB 효과와 Outbox 줄을 함께 되돌린다. 외부 효과(Slack·다른 HTTP)는 롤백되지 않으니 같은 트랜잭션에서 Outbox 줄로 쌓거나 멱등으로 만든다. `handle` 이 직접 외부를 부르면 재시도에서 두 번 나갈 수 있다.
- 앱이 직접 쓰는 것: 카드 종류(`register_card_kind`)와 보내기(`slack.post_card`)의 스코프 검사는 앱 몫이다(`post_card` 는 테넌트만 본다). `post_card` 호출 전에 `slack.read` 등 앱의 규칙으로 막는다.
- **새 설정 `SANDCORP_KIT["ADAPTERS"]["slack.api"]["http"][<계정>]["OPTIONS"]["API_BASE"]`(선택, 기본 `https://slack.com`)**: Web API 호출(`/api/…`)과 승인 화면(`/oauth/v2/authorize`)이 모두 이 뿌리를 쓴다. 가짜 Slack 서버를 쓰는 검토 환경이 바꾼다. 받는 값은 `https://호스트[:포트]` 뿌리만이고, `http://` 는 호스트가 `localhost`·`127.0.0.1`·`::1` 일 때만이다(그 출처를 `OUTBOUND.ALLOW` 에도 넣어야 관문이 통과시킨다). 경로·질의·끝 `/` 가 붙은 값은 기동 검사 `kit_slack.E003`(Error)이고 어댑터도 `KitConfigError` 로 거부한다. 봇 토큰은 이 뿌리의 메시지·사용자 조회 요청에만 실리고 리다이렉트는 따라가지 않는다.
- **Slack 단추 거부는 누른 사람에게만 보인다**: 연결된 계정이 없는 사람·게스트·2시간(`SANDCORP_KIT["SLACK"]["STALE_AFTER"]`, 기본 `2h`) 지난 카드·앱 처리기가 올린 거부(`NotPermitted`·`Rejected`·`Conflict`)는 처리기를 부르지 않거나 거기서 멈추고 `chat.postEphemeral` 로 그 사람에게만 알린다. 앱이 직접 대신 처리할 것은 없다. 앱 처리기가 거부를 올리면 그 글이 그대로 보이니 사용자에게 보여도 되는 문장으로 쓴다. `slack.api` 어댑터 Protocol 에 `post_ephemeral` 이 더해졌다 — 직접 쓴 어댑터가 있으면 같은 메서드를 더한다(Slack 앱에 `chat:write` 스코프면 충분하다).
- **Slack 카드를 앱이 올리고 다시 그린다**: `slack.post_card(principal, kind, target_id, channel)`(호출자 트랜잭션에 `SlackCard` 와 Outbox `slack.card.post`)·`slack.redraw(kind, target_id)`(그 대상의 카드마다 `slack.card.draw`)·`slack.refresh_channels(principal)`(스코프 `slack.read`, 봇이 든 공개 채널)·`GET /kit/slack/channels/`. 일시 오류는 Outbox 간격표로 8번째까지, `channel_not_found`·`not_in_channel` 은 곧바로 `dead`(카드 줄은 `ts` 없이 남는다). `slack.api` 어댑터 Protocol 에 `bot_channels` 가 더해졌다 — 직접 쓴 어댑터가 있으면 같은 메서드를 더한다(Slack 앱에 `channels:read` 스코프, 이미 기본 `SCOPES` 에 있다). 봇 토큰은 `users.conversations` 요청에도 실린다.
- **Slack 토큰 무효는 설치를 멈춘다**: Slack 이 `invalid_auth` 계열을 답하거나 `POST /kit/slack/events/` 로 `app_uninstalled`·봇 `tokens_revoked` 가 오면 설치가 `needs_reconnect` 가 되어 보내기·다시 그리기·새 단추가 멈춘다(채널 설정은 그대로). 같은 테넌트의 재설치(OAuth)가 같은 줄을 `connected` 로 되돌린다. 마이그레이션 `kit_slack.0003`(`reconnect_reason`·`reconnect_needed_at`·`status` 선택지). Slack 앱 쪽에서 Event Subscriptions 의 Request URL 을 `https://<호스트>/kit/slack/events/` 로 두고 `app_uninstalled`·`tokens_revoked` 를 구독해야 한다.

## 0.13.0

새 모듈 `kit_mailbox`(M19, `spec/modules/mailbox.md`) — 깨지는 변경 없음. 테넌트가 Google(Gmail)·Microsoft(회사 계정) 메일 계정을 OAuth 로 연결하면 앱이 그 계정으로 메일을 보내고 Outlook 폴더를 읽는다.

- 연결: `POST /kit/mailbox/connect/`·`<id>/reconnect/`·`<id>/extend/`·`<id>/disconnect/`·`GET /kit/mailbox/oauth/callback/`, 연결 줄 `MailConnection`(토큰은 `EncryptedField`, 전이표 `connected`⇄`needs_reconnect`·둘 → `disconnected`, 같은 계정은 테넌트 하나만 — 다른 테넌트가 잇으면 `account_taken`). state 는 서명·1회·세션·시작한 사람에 묶인다.
- 갱신·오류 가름: `ensure_access` 가 줄을 잠그고 한 번만 갱신한다. `invalid_grant`·범위 빠짐·동의 철회·`domainPolicy` 는 `needs_reconnect`(감사 `mailbox.invalidated`, 신호 `mailbox.connection.invalidated`), 429·5xx·시간 초과는 `Transient`.
- 보내기·읽기(`MailboxClient` 한 곳): `send_mime`(Gmail raw·Graph `sendMail`, Graph 답장), `list_folders`, `delta`·`ack_delta`(끊긴 기간은 `GAP_DAYS` 만큼 메우고 `truncated` 로 알림), `find_dsn`, `find_sent`, `get_message`. 읽기는 Microsoft 줄에 `Mail.Read` 가 있을 때만(`extend` 로 범위를 늘린다).
- 운영: admin(읽기 전용 + `disconnect` 액션, 비밀·시작점 칸 제외, 문맥 테넌트 줄만), `manage.py kit_mailbox status|disconnect|poll`, 점검 `kit_mailbox.E001`·`E002`·`E003`.
- 검토 환경: `SANDCORP_KIT["MAILBOX"]["ENDPOINTS"]`(`google_authorize`·`google_oauth`·`gmail`·`ms_login`·`graph`)로 공급자 주소를 가짜 서버로 돌린다. `kit_mailbox fake-server`·`fake-put`·`fake-show`·`fake-revoke`·`fake-gap --days N`·`fake-timeout`. 가짜 동의 화면에서 연결·거부·범위 일부·다른 테넌트의 계정·관리자 동의(`AADSTS65001`) 다섯 길을 고른다. 운영(`DEBUG`·`DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 모두 꺼짐)에서 `ENDPOINTS` 를 바꾸면 기동을 거부한다(`E003`).
- 데모: `demo_seed` 가 한빛의 Microsoft 줄과 둘째 테넌트 `dasom` 의 줄(가짜 서버의 같은 계정)을 만든다.

### 올릴 때

- **쓰려면**(안 쓰면 바꿀 것 없다): `INSTALLED_APPS` 에 `"sandcorp_kit.mailbox"`(의존: core·audit·perm·privacy), extras `mailbox`(`sandcorp-kit[mailbox]`, 추가 의존 없음 — 토큰 봉인은 `privacy`), `python manage.py migrate kit_mailbox`(0001), 앱 URL 에서 `api.add_router("kit/mailbox/", mailbox_router(principal_of))`.
- **설정** `SANDCORP_KIT["MAILBOX"]`: `REDIRECT_URI`(`https://<호스트>/kit/mailbox/oauth/callback/`)·`RETURN_URL`(필수, 없으면 `kit_mailbox.E001`)·`STATE_TTL`·`GAP_DAYS`. `SLOTS["mailbox.provider"] = "http"` 와 `ADAPTERS["mailbox.provider"]["http"][<계정>]["OPTIONS"]` 의 클라이언트 키 넷: `GOOGLE_CLIENT_ID`·`GOOGLE_CLIENT_SECRET`·`MICROSOFT_CLIENT_ID`·`MICROSOFT_CLIENT_SECRET`(쓰는 공급자의 한 쌍은 완전해야 하고, 아니면 `kit_mailbox.E002`).
- **공급자 앱에 주소 둘을 모두 등록한다**: 콜백 주소(`MAILBOX.REDIRECT_URI`)와 `MAILBOX.RETURN_URL`. 관리자 동의 길이 `RETURN_URL` 로 돌아오므로 빠뜨리면 Microsoft 가 `AADSTS50011`(회신 주소 불일치)로 막는다.
- 스코프 `mailbox.manage`(연결·재연결·늘리기·끊기)·`mailbox.read`(목록·상태)를 역할에 준다.
- 운영에서는 `MAILBOX["ENDPOINTS"]` 를 두지 않는다(두면 `kit_mailbox.E003` 으로 기동 거부). 검토 서버의 주소는 `OUTBOUND["ALLOW"]` 에도 넣어야 관문이 통과시킨다.
- 앱이 직접 정하는 것: 조회 주기·건 연결·답장의 뜻, 효과 미상(`mailbox_send_unknown`) 뒤 `find_sent` 로 판정하는 일.

## 0.14.0

mailbox 첫 사용에서 나온 빈 곳(#356·#357) — 깨지는 변경 없음. 아래 `Folder`·`MessageHead`·돌아오는 질의는 모두 덧붙이기다.

- 녹음 고정본이 휠에 실린다(#356): `sandcorp_kit/mailbox/recorded/`(`mailbox.testing.RECORDED`). `kit_mailbox fake-server` 의 `--recorded` 와 `FakeProviders` 기본값이 이것이라 휠만 깐 환경에서도 `--recorded` 없이 뜬다. 원본은 `spec/vectors/mailbox/recorded/` 이고 두 폴더가 같은지 시험이 본다. 납품 묶음(`tools/kit-vendor`)은 따로 복사하지 않고 휠의 것을 쓴다.
- `list_folders` 가 하위 폴더와 종류를 준다(#356): `childFolders` 를 끝까지 따라 내려가고(깊이 10·1000 개 — 넘으면 담기와 쪽 이어받기를 멈추고 그 층의 부모에 `truncated=True`, 같은 `nextLink` 가 되풀이돼도 멈춘다), `Folder` 에 `parent_id`·`path`·`kind`·`truncated` 를 덧붙였다(앞 `id`·`name` 자리는 그대로). `kind` 는 Graph v1.0 잘 알려진 폴더 이름(`inbox`·`sentitems`·`drafts`·`junkemail`·`deleteditems`·`archive`)을 하나씩 조회해 id 로 맞추며 표시 이름으로는 가르지 않는다(없으면 `None`). 호출은 종류 6 + 목록 쪽들 + 하위가 있는 폴더마다. Gmail 줄은 그대로 `FeatureUnavailable`. 가짜 서버·`put_folder(parent=, kind=)`·`fake-put --folder-name --parent --folder-kind` 가 이를 받는다.
- 돌아오는 주소에 `intent`·`connection` 이 실린다(#356): `RETURN_URL?mailbox=…&reason=…` 뒤에 `intent`(`connect`·`reconnect`·`extend`)와 연결 줄 id `connection`. 실패에도 실린다. 값은 state 에 묶인 것만이고 시작한 사람·세션 확인 뒤에야 실린다 — 새 연결이 `account_taken`·`already_connected`·`cancelled` 등으로 끝나면 `connection` 은 없고 다른 테넌트의 줄 id 는 어디서도 보이지 않는다. 기존 키(`mailbox`·`reason`·`consent_url`)와 순서는 그대로다.
- 받은 메일 머리에 `internetMessageHeaders` 와 보낸 이 이름이 실린다(#357): `MessageHead` 에 `sender_name`·`headers`(원문 순서·중복 유지)·`headers_truncated` 를 덧붙였다. 머리는 64KB(`HEADERS_BYTE_LIMIT`)까지 앞에서부터 담고 넘으면 거기서 멈춰 `headers_truncated=True`. `delta`·`get_message` 가 같은 칸을 준다. `put_mail(headers=, sender_name=)`·`kit_mailbox fake-put --header 이름:값 --sender-name`.
- 0.13.0 에서 빠졌던 것을 적는다: `GET /kit/mailbox/`(연결 목록, 스코프 `mailbox.read`)가 0.13.0 부터 있었고, 운영(`DEBUG`·`DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 모두 꺼짐)에서도 `MAILBOX["ENDPOINTS"]` 가 기본값과 같은 값이면(끝 `/` 를 뗀 비교) `kit_mailbox.E003` 이 막지 않는다.

### 올릴 때

- 바꿀 것 없다. 새 설정·마이그레이션 없음(`makemigrations --check` 변화 없음).
- `list_folders` 의 `Folder` 를 위치 인자로 풀던 코드는 그대로 돈다(뒤에 칸이 늘었을 뿐 — 튜플 풀기로 세 칸만 받았다면 이름으로 읽도록 바꾼다). 호출 수가 늘어(종류 6 + 하위가 있는 폴더마다) 폴더가 많은 사서함에서 한 번 부르는 시간이 길어진다.
- 돌아오는 주소의 질의를 정확히 비교하던 앱(`?mailbox=connected` 와 같은지 등)은 `intent`·`connection` 이 더 붙으니 `mailbox`·`reason` 키만 읽도록 바꾼다.
- 납품 묶음을 쓰는 곳: `spec_vectors/mailbox/recorded` 가 더는 복사되지 않는다(휠 안의 `sandcorp_kit/mailbox/recorded/` 를 쓴다).

## 0.15.0

- `core.outbox.hasten`(#359): 조건에 맞는 대기(`pending`) 행의 `due_at` 을 지금으로 당긴다 — 다음 worker 바퀴가 곧바로 시도한다. 한 번의 조건부 UPDATE 이고 당긴 행 수를 돌려준다. 앱이 `Outbox.due_at` 을 직접 고치던 자리를 대신한다. 깨지는 변경 없음.

### 올릴 때

- 바꿀 것 없다. 새 설정·마이그레이션 없음(`makemigrations --check` 변화 없음).
- 앱이 `Outbox.objects.filter(...).update(due_at=...)` 로 당기던 곳은 `outbox.hasten(topic=..., key_prefix=... | ids=...)` 로 바꾼다. 직접 고치던 식은 임대 중·dead 행까지 건드리고 이미 지난 행을 늦출 수 있었다 — `hasten` 은 `pending` 이고 임대가 없고 `due_at > now` 인 행만 당긴다.
- `topic` 만 주면 `InvalidArgs` 다(전부를 실수로 당기지 않는다). `key_prefix` 나 `ids` 를 함께 준다.

## 0.16.0

slack 빈 곳 셋(#351·#352·#364) — 깨지는 변경 없음. 기본값은 지금 동작 그대로다.

- 끊을 때 토큰 폐기(#351): `disconnect` 가 끊기가 **커밋된 뒤**(`transaction.on_commit`) Slack `auth.revoke` 를 부른다 — HTTP·admin·앱 호출·관리 명령이 모두 한 길이고, `ATOMIC_REQUESTS`·앱 `atomic` 이 롤백되면 폐기도 없어 줄은 `connected` 로 토큰과 함께 남는다. 폐기하는 토큰은 행을 잠근 채 읽은 그 줄의 것이다. 실패해도(일시 오류·이미 무효) 끊기는 그대로이고, 결과는 새 감사 `slack.token_revoked`(`meta.revoke` `ok`·`failed`·`meta.revoke_error`)에 남는다. 감사 `slack.disconnected` 의 `meta.revoke` 는 `scheduled`·`skipped` 다(0.16.0 은 아직 안 나갔으므로 호환 문제 없음). `needs_reconnect` 줄은 부르지 않는다. 어댑터 Protocol 에 `auth_revoke(token)` 이 늘었다(fake 도).
- `response_url`(#351): 받기가 `response_url` 을 `hooks.slack.com` 주소일 때만 payload 에 싣는다. 끊긴 team 의 단추는 눌린 사람에게만 보이는 「연결이 끊겼습니다」 글을 Outbox `slack.reply` 로 받는다(보안 기록 `slack.unknown_team` 의 `reason` 은 이 경우 `disconnected`). 어댑터 Protocol 에 `respond(url, text)` 가 늘었다.
- `SlackInstallation.team_name`(#351): `oauth.v2.access` 의 `team.name`. 재설치 때 새로 쓰고, 안 오면 있던 이름을 지우지 않는다.
- 처리기 반환 갈래(#352): `handle` 이 문자열 대신 `CardResult(state, reply)` 를 돌려줄 수 있다 — 거부 없이 본인 답을 남기고도 처리기 효과·감사·다시 그리기가 커밋된다. `UNCHANGED`(= `CardResult()`)는 「바뀐 것 없음」이라 `chat.update` 를 내지 않는다. 문자열 반환과 값을 안 돌려준 `None` 은 그대로(다시 그린다) — 명시한 `CardResult` 만 건너뛴다. 본인 답을 쌓은 뒤 실패·거부가 오면 답·그리기 줄·처리기 효과가 함께 없어진다.
- `SLACK["TEXTS"]`(#352): `NO_ACCOUNT`·`GUEST`·`STALE`·`FAILED`·`DISCONNECTED`. 기본 글은 지금과 같고 모르는 열쇠·비었거나 공백뿐인 값은 `kit_slack.E004`.
- 카드 알림 만료(#364): 설정 `SLACK["CARD_EXPIRES_AFTER"]`(기본 없음)와 건별 `post_card(..., expires_after=timedelta)`. Slack 을 부르기 직전마다(재시도 포함) 지났는지 보고 버린다. 버린 줄은 Outbox `done` + `last_error=card_expired`(`dead` 가 아니다), `SlackCard.expired_at`(정본 — 만료를 쓴 뒤 워커가 죽어도 `lookup` 이 이 칸에서 `card_expired` 를 채운다), 감사 `slack.card_expired`. 틀린 설정은 `kit_slack.E005`.
- 마이그레이션 `kit_slack.0004`: `SlackInstallation.team_name`(기존 줄은 빈 글)·`SlackCard.expired_at`.

### 올릴 때

- `manage.py migrate` — `kit_slack.0004` 가 칸 둘을 더한다(기본값이 있어 기존 줄은 그대로).
- 앱이 `slack.api` 어댑터를 직접 구현했다면 `auth_revoke(token)`·`respond(url, text)` 를 더한다(키트의 `http`·`fake` 는 이미 있다).
- 앱 쪽 우회를 걷어낸다:

  | 지금 앱이 하던 것 | 0.16.0 |
  |---|---|
  | 처리기를 감싸 `Rejected` 로 본인 답을 내고 처리기 효과를 되살림 | `CardResult(state, reply)` |
  | 눌려도 안 바뀌는 단추의 `chat.update` 를 막으려 처리기를 감싸 가짜 만료 | `UNCHANGED` |
  | `replies.NO_ACCOUNT` 등 모듈 상수 바꿔치기 | `SLACK["TEXTS"]` |
- 새 설정: `TEXTS`·`CARD_EXPIRES_AFTER`. 새 상태·이름: Outbox `slack.reply`, `last_error=card_expired`, 감사 `slack.card_expired`·`slack.token_revoked`(`meta.revoke` `ok`·`failed`, `meta.revoke_error`)와 `slack.disconnected` 의 `meta.revoke`(`scheduled`·`skipped`), 보안 기록 `slack.unknown_team` 의 `reason=disconnected`, 점검 `kit_slack.E004`·`E005`.

## 0.17.0

Anthropic 을 API 키 없이 workload identity federation 으로 부르기(#368) — 깨지는 변경 없음. `API_KEY` 만 쓰는 설정은 지금 그대로 `x-api-key` 로 나간다.

- `anthropic` 계정 `OPTIONS.FEDERATION`: 외부 OIDC 발급자의 짧은 JWT 를 Anthropic 액세스 토큰으로 바꿔(`POST /v1/oauth/token`) `/v1/messages`·`/v1/models`(health 포함)에 `authorization: Bearer` 로 보낸다. 교환도 관문(`core.outbound` `configured`)이고, 교환·신원 요청은 `OUTBOUND.ALLOW` 를 따른다. 액세스 토큰은 계정별 프로세스 캐시(스레드 안전)에 두고 만료 120초 전(수명 240초 미만이면 절반 지점)에 다시 교환한다 — 시각은 코어 clock.
- 401 이면 캐시를 버려 한 번만 다시 교환·재전송한다(처리 전 거부라 안전). 두 번째 401 과 그 밖 상태는 지금처럼 오류, 교환 실패는 `ProviderError(answered=False)`. 비밀·JWT·액세스 토큰은 예외 메시지·로그·`repr` 에 나오지 않는다.
- 신원 토큰 공급자 `IDENTITY.KIND`(이름 표 `ai.federation.IDENTITY_KINDS`, 점 경로도 받는다): `oidc_client_credentials`(발급자 token endpoint 에서 client_credentials 로 JWT 를 받는다 — `client_secret` 은 그 endpoint 폼에만, 교환마다 새 JWT), `file`(교환마다 `PATH` 를 읽는다).
- 새 점검 `kit_ai.E004`: `API_KEY` 와 `FEDERATION` 을 함께 줌·`FEDERATION` 필수 칸 빠짐·모르는 `KIND`.
- 실계정으로는 확인하지 않았다(시험은 가짜 Anthropic·가짜 발급자만) — `spec/modules/ai.md` 「FEDERATION」.

### 올릴 때

- 바꿀 것 없다. 새 설정은 선택이고 마이그레이션 없음(`makemigrations --check` 변화 없음).
- API 키를 걷어내려면 anthropic 계정 `OPTIONS` 에서 `API_KEY` 를 지우고 `FEDERATION` 을 넣는다(둘 다 두면 `kit_ai.E004`). Anthropic 쪽 준비(issuer 등록 → 서비스 계정 → `workspace:developer` 규칙 → env)는 `django/README.md` 「AI — Anthropic 을 API 키 없이」.
- 새 설정:

  | 칸 | 필수 | 뜻 |
  |---|---|---|
  | `FEDERATION.RULE_ID`·`ORGANIZATION_ID` | 예 | 교환 본문 `federation_rule_id`·`organization_id` |
  | `FEDERATION.SERVICE_ACCOUNT_ID`·`WORKSPACE_ID` | 아니오 | 있으면 교환 본문에 |
  | `FEDERATION.TOKEN_URL` | 아니오 | 기본 `{BASE_URL}/v1/oauth/token` |
  | `FEDERATION.IDENTITY.KIND` | 예 | `oidc_client_credentials`·`file`·점 경로 |
  | `IDENTITY.TOKEN_URL`·`CLIENT_ID`·`CLIENT_SECRET` | `oidc_client_credentials` 는 예 | 발급자 token endpoint·자격 |
  | `IDENTITY.RESOURCE`·`SCOPE` | 아니오 | RFC 8707 resource·scope |
  | `IDENTITY.PATH` | `file` 은 예 | 교환마다 읽는 JWT 파일 |

## 0.18.0

메일함 클라이언트 키 쌍이 없으면 앱은 뜨고 메일함 연결만 꺼진다(#371) — 깨지는 변경 없음.

- `kit_mailbox.E002` 의 「키 쌍이 하나도 없음」 갈래가 경고 `kit_mailbox.W001` 로 내려갔다(hint 「메일함 연결이 꺼진다」). 반쪽 쌍(ID 만·secret 만)은 그대로 `E002` 에러, `E001`·`E003` 도 그대로.
- 키 쌍이 없는 공급자로 연결을 시작하면(`start_connect`·`start_reconnect`·`start_extend`, HTTP `connect/`·`reconnect/`·`extend/`) 500 대신 `Rejected`(400, 코드 `mailbox_not_configured`). 콜백은 `reason=mailbox_not_configured`.
- 새 `service.configured_providers() -> list[str]` — 키 쌍이 완전한 공급자만.

### 올릴 때

- 키 쌍 없는 설정은 이제 시스템 검사 에러가 아니라 경고로 뜬다(마이그레이션 없음). 반쪽 쌍은 여전히 에러.
- 화면은 `service.configured_providers()` 로 연결 단추를 숨길 수 있다. `GET /kit/mailbox/` 응답은 그대로다.

## 0.19.0

anthropic 어댑터가 생각을 늘 명시하고, 출력 한도에서 잘린 답을 따로 드러낸다(#373) — 마이그레이션 없음, 깨지는 변경 없음.

- `service.run(..., thinking="adaptive"|"off", effort="low"…"max")` 와 프롬프트 판 `params` 의 같은 이름. anthropic 요청에 `thinking` 이 늘 실리고(`adaptive`/`disabled`) `effort` 는 `output_config.effort` 로 간다.
- 생각을 켠 anthropic 호출의 `max_tokens` = 답 길이 + `AI.THINKING_RESERVE`(기본 2048, `llm.output_ceiling`). 예약액도 그 값을 쓴다.
- `LlmResponse.stop_reason`·`.truncated`, `AiRun.output` 의 `stop_reason`·`truncated`, `service.truncated(run)`. JSON 을 기대한 호출이 잘리면 `AiRun.error_code="output_truncated"`(`raise_for` 는 `ai_unavailable`, `extra.reason="truncated"`). 새 HTTP 오류 code 없음.

### 올릴 때

- anthropic 호출의 요청 본문에 `thinking` 이 새로 실리고 `max_tokens` 가 2048 커진다(생각을 끄면 그대로). 짧은 JSON 추출 용도는 `params` 에 `"thinking": "off"` 를 두면 이전 동작에 가깝다.

## 0.20.0

로그아웃할 때 로그인 제공자의 세션도 끝낸다(#377, OIDC RP-Initiated Logout) — 마이그레이션 없음. 설정 OIDC 제공자에 `post_logout_redirect_uri` 를 적지 않은 앱은 전과 완전히 같다(204, 세션에 토큰도 없다).

- 설정 OIDC 제공자 `PROVIDERS[이름]["post_logout_redirect_uri"]`(선택, 절대 https 주소 — 개발은 `OUTBOUND.ALLOW` 출처만 http). 글자 그대로(끝 슬래시 포함) 보내며 요청 값으로 바꿀 수 없다. 모양이 틀리면 `kit_auth.E010`.
- 켠 제공자로 로그인하면 검증을 통과한 ID 토큰을 서버 세션(`kit_auth_id_token`)에 두고 로그인 방법(`kit_auth_method`)을 적는다. TOTP 대기 중에는 대기 표시 안에만 있고, 계정 연결로 받은 토큰은 두지 않는다. 세션을 쿠키에 담는 엔진(`signed_cookies`)이면 시작 점검 `kit_auth.E015`.
- `session.logout(request)` 이 앱 세션을 지우고(늘 먼저) 제공자 로그아웃 주소 또는 `None` 을 돌려준다. 발견 문서의 `end_session_endpoint`(문자열이 아니거나 https 가 아니면 없는 것) 에 `id_token_hint`·`client_id`·`post_logout_redirect_uri` 를 붙인다. 발견 실패·예외여도 로그아웃은 끝난다. `Discovery.end_session_endpoint` 가 생겼다.
- `POST /kit/auth/logout/`: 주소가 없으면 204, 있으면 200 `{"end_session_url"}`. 두 응답 모두 `Cache-Control: no-store`.
- 이 기능 전에 로그인한 세션(방법 표시 없음)은 이어진 제공자 가운데 켠 것이 딱 하나일 때만 `id_token_hint` 없이 주소를 받는다. 비밀번호 로그인은 늘 204.
- `@sandcorp-kit/ui` 클라이언트 `logout()` 은 주소 또는 `null` 을 돌려준다(전에는 `void`).
- 시험 도구 `FakeOidcIssuer.end_session_endpoint`.

### 올릴 때

- 켜려면 OIDC 제공자 설정에 `post_logout_redirect_uri` 를 적는다. 인증 서버(발급자)에 같은 주소를 글자 그대로(끝 슬래시 포함) 로그아웃 뒤 돌아올 주소로 등록해야 한다.
- 앱은 `session.logout(request)` 의 반환값이나 `POST /kit/auth/logout/` 200 응답의 `end_session_url` 로 사용자를 보내야 한다(없으면 204 — 앱 로그아웃만). `@sandcorp-kit/ui` 를 쓰면 `logout()` 이 돌려준 주소로 `window.location.assign` 한다.
- `form-action` CSP 를 쓰는 앱은 인증 서버 출처를 더한다(로그아웃 주소로 이동·폼 전송).
- 프록시·접근 로그가 `id_token_hint` 질의를 남기지 않게 한다(주소에 ID 토큰이 든다 — 앱이 사용자를 그 주소로 보낼 때 인증 서버 쪽 로그에 남는 것은 인증 서버 몫).
- 세션을 쿠키에 담는 `signed_cookies` 세션 엔진에서는 켤 수 없다(`kit_auth.E015`).

## 0.21.0

`kit_worker` 가 종료 신호(SIGTERM·SIGINT)를 받으면 새 일을 집지 않고, 도는 일은 시간 안에 끝내거나 끊어 놓아주고 10초 안에 종료 코드 0 으로 끝난다(#381) — 마이그레이션 없음, 깨지는 변경 없음. 컨테이너에서 `kit_worker` 가 PID 1 이면 처리기가 없는 SIGTERM 이 무시돼 `docker stop` 이 10초 뒤 SIGKILL(종료 코드 137)을 보냈고, 그동안 집어 둔 행(한 번에 최대 20)이 임대 만료까지 잡힌 채 남았다.

- `core.shutdown`: 신호를 받으면 새 일을 집지 않고(`requested()`), 신호 뒤 `STOP_AFTER`(7초, `kit_worker --stop-after`)에 도는 일을 끊는다(`Interrupted` — `BaseException` 이라 처리기의 `except Exception` 이 삼켜 실패로 적지 못한다). 남은 3초(`RESERVE`)는 알림·콜백 상한 `GRACE` 1초 + 놓아주기 상한 `RELEASE` 1초 + 인터프리터 종료 1초다.
- 끊지 않는 것은 DB 상태 쓰기뿐이다(`shield()`: 집기·끝 쓰기·재시도 쓰기, 미룬 끊김은 앱 코드 직전의 `checkpoint()` 가 올린다). 알림 수신자(`kit_ops_alert`)·`failed` 콜백·사건 내기·`on_commit` 콜백 같은 앱 코드는 결과를 기록한 **뒤** `GRACE` 까지만 돌고 강제로 끊긴다(`notify()`·`committing()`) — 끊겨도 기록된 결과는 그대로이고 행은 놓이지도 다시 돌지도 않으며, 빠진 알림은 어느 행의 무슨 알림인지 로그(`sandcorp_kit.worker`, WARNING)에 남는다. 놓아주기가 `RELEASE` 를 넘기면 포기하고(`Abandoned`) 종료 코드 0 으로 끝낸다 — 임대 만료가 푼다. 파이썬이 끊을 수 없는 C 호출(DB 드라이버 안)은 spec 「종료 신호」의 한계다.
- 신호 처리기는 잠금을 잡지 않는다(플래그 하나 — `Event.set()` 교착 없음). 주 스레드가 아닌 곳에서 도는 `kit_worker` 는 처리기·알람을 걸지 않고 전처럼 돈다(예전엔 `ValueError`).
- 놓아주기는 내가 아직 임대한 행만 바꾸는 한 번의 조건부 UPDATE 다. Outbox 새 간선 `release`(`sending`→`pending`), JobRun 새 간선 `release`·`lapse`. 집어 두고 시작하지 않은 행은 `attempts` 를 되돌려 바로 집히고, 밖으로 나갔을 수 있는 Outbox 행은 `lookup_first` 를 켜 다음 집기가 `lookup` 부터 한다(두 번 나가지 않는다). 본문에 들어간 JobRun 은 임대 만료와 같게 `running`·임대 끝으로 둔다.
- `worker.add_step(step, *, release=None)` — `release(worker_id)` 는 선택이다. 이미 등록한 `add_step` 함수·처리기는 고치지 않아도 그대로 돈다. 종료가 요청되면 더 불리지 않고, 도는 중이면 시간이 되어 끊긴다.
- `kit_worker --once` 는 신호 처리기를 걸지 않는다 — 출력·동작 그대로.

### 올릴 때

- compose `stop_grace_period` 를 **기본 10초보다 줄이지 않는다**(`ops/django/compose.yml` 의 worker 에 10초로 적었다). 늘렸다면 `kit_worker --stop-after` 도 `stop_grace_period − 3` 초로 맞춘다. 컨테이너에서 PID 1 이 `python manage.py kit_worker` 여도 init 은 필요 없다.
- 도는 일이 7초를 넘길 수 있으면 배포 중에 끊길 수 있다. Outbox 처리기는 `lookup`(앞 시도가 닿았는지)을 구현해 두면 다시 보내지 않고 `done` 으로 잇는다 — `lookup` 이 없으면(`FunctionHandler` 기본) 끊긴 행은 `unknown`(사람 확인)이 된다. 예약 작업은 `retries ≥ 1` 로 두고 본문을 멱등으로 짠다 — `retries=0`(기본)이면 끊긴 회차는 다음 집기에 `timeout` 이 된다.
- 종료 신호를 받은 `kit_worker` 의 로그에 「종료 신호를 받아 끝냈다」 한 줄이 남는다(`sandcorp_kit.worker`, INFO).

## 0.22.0

메일 주소 없이 링크로 테넌트에 초대한다(#387) — **마이그레이션 있음**(`kit_core.0007`, `kit_perm.0003`), 깨지는 변경 없음.

- `perm.invites`: `create_invite`·`cancel_invite`·`peek_invite`·`accept_invite`. 링크는 기한(`PERM["INVITE_DAYS"]`, 기본 7일)이 있고 한 번만 쓴다. 토큰은 만든 직후 한 번만 돌려주고 해시로만 저장한다. 링크 주소와 화면은 앱 몫이다.
- HTTP(`perm.http.router`): `POST invites/`·`DELETE invites/<id>/`·`POST invites/peek/`·`POST invites/accept/`(spec/openapi/perm.yaml). 살펴보기·받기는 테넌트 머리 없이 부른다.
- 역할 규칙(`owner_only`·`delegation_ceiling`)은 `assign_role` 과 같은 함수다. 만든 뒤 초대한 사람이 그 권한을 잃으면 링크는 취소된 것과 같다.
- `PERM["INVITE_CHECK"]`: 받기 직전에 앱이 거절하는 함수 `(invite, user)`. 사용자 행을 잠근 뒤에 부른다. 같은 정책을 거는 다른 길은 `invites.lock_user` 를 먼저 부른다.
- `Membership.disabled_at`(core): 마지막으로 `disabled` 로 저장한 때. 그보다 먼저 만든 초대로는 돌아오지 못하고, 다시 들어올 때 남아 있던 역할 배정은 지운다.
- 새 오류 `invite_unusable`(409, `reason` ∈ expired·canceled·used·removed).
- 고침(#385): 워커 감시 루프가 일시적인 DB 연결 오류를 만나면 error 가 아니라 warning 으로 남긴다.

감사 기록에 보관 기간을 둔다(#388). `SANDCORP_KIT["AUDIT"]["RETENTION"]`(`"365d"`·`"18m"`·`"2y"`)을 적으면 그보다 오래된 업무 변경·보안 기록을 날마다 지운다. 적지 않으면 전과 같이 아무것도 지우지 않는다.

- 주기 작업 `audit.events.purge`(매일 03:50, 전역 — `sandcorp_kit.jobs` 와 `kit_worker` 필요), 관리 명령 `kit_audit_purge`, 함수 `audit.retention.purge_expired()`. 테넌트가 없는 행·지워진 테넌트의 행도 지운다.
- 해시 사슬에 든 행은 앞쪽만 지우고 사슬 머리의 닻(`anchor_seq`·`anchor_hash`)을 옮긴다. `kit_audit_verify` 는 닻부터 검사한다. 끊긴 곳에서는 파기를 멈춘다.
- `AuditEvent` 를 다시 저장하거나 고치거나 지우면 `AuditImmutable` 이 난다.
- 전자서명 `kit_documents verify` 는 보관 기간이 지난 일의 감사 행이 없어도 실패로 치지 않는다.
- 시스템 검사 `kit_audit.E004`(보관 기간의 꼴).

### 올릴 때

- `migrate` 를 돌린다. `kit_core.0007` 은 `Membership` 에 null 허용 열 하나를 더하고, `kit_perm.0003` 은 표 `kit_perm_invite` 를 만든다. 올리기 전에 끈 멤버십의 `disabled_at` 은 null 이다(그때는 초대가 없었다).
- 내보내기는 `disable_membership` 이나 `save` 로 한다. `QuerySet.update(status=…)`·행 삭제로 내보낸 사람은 옛 초대를 막지 못한다.
- 테넌트를 지우는 앱 코드가 있으면 그 테넌트의 `Invite` 행을 먼저 지운다(`with_tenant(t)` 안에서 `Invite.objects.all().delete()`) — `tenant` FK 가 `PROTECT` 다.
- `migrate` — `kit_audit` 0002(사슬 머리에 닻 두 칸, DB 기본값이 있어 옛 코드와 함께 돌아도 된다).
- 앱·시험 코드가 `AuditEvent` 를 `update`·`delete`·다시 `save` 했다면 이제 `AuditImmutable` 이 난다.
- 켜려면 `AUDIT.RETENTION` 을 적는다. 처음 도는 날은 밀린 행이 모두 지워진다(한 트랜잭션은 1000행). 전자서명 증거를 감사 행까지 남겨야 하면 계약 보존 기간보다 길게 둔다.

## 0.23.0

**동작 변화** — 역할이 막은 MCP 도구 호출에 403(`insufficient_scope` 챌린지) 대신 까닭을 준다(#394). 마이그레이션·설정 변경 없음.

- 검증을 마친 토큰의 스코프(`scope_map` 을 거친 값)에는 도구 스코프가 있고 역할에만 없으면 HTTP 200 의 도구 오류(`isError: true`, `structuredContent.error = "insufficient_scope"`)다. `WWW-Authenticate` 는 없다. 문장은 `이 도구를 쓸 권한이 없다. 다시 연결해도 달라지지 않는다`.
- 토큰에 스코프가 없는 호출(역할에도 없는 경우 포함)은 전과 같은 403 이다. `PRINCIPAL_RESOLVER` 를 쓰는 앱과 테넌트 없는 주체의 답도 전과 같다. 배치 안의 호출도 같은 기준으로 갈린다.
- 도구가 실행되지 않는 것, 보안 기록, 호출 감사(`denied`·`insufficient_scope`)는 전과 같다.

### 올릴 때

- 역할이 막은 호출에 HTTP 403 을 기대하는 앱 시험은 200 과 `result.isError` 로 바꾼다. 403 으로 다시 동의받기를 시작하는 클라이언트는 고칠 것이 없다.

## 0.24.0

**시험 도구** — transactional 시험 뒤에 쓴 표만 비우는 코드를 앱도 가져다 쓴다(#397). 마이그레이션·설정·운영 동작 변경 없음.

- `sandcorp_kit.core.db_testing`: pytest 플러그인. `transaction=True`·`live_server` 시험의 끝에서 전 테이블 flush + post_migrate 대신 쓴 표만 비우고, 안 되면 전체 flush 로 돌아간다(조건은 `spec/testing.md`). 끝에 「transactional teardown — 쓴 표만 N · 전체 flush M」 한 줄을 낸다. `KIT_TEST_FULL_FLUSH=1` 이면 끈다.
- 확인 도구 `assert_fast_teardown()`.
- `live_server` 의 아직 끝나지 않은 요청이 쓰던 행은 커밋을 기다렸다가 지운다. 앞 시험에서 열린 채 남은 서버 스레드의 지속 연결이 쓴 것도 센다.

### 올릴 때

- 루트 `conftest.py` 에 한 줄을 더하고, 같은 일을 하던 앱의 fixture·`TransactionTestCase` 패치는 지운다. PostgreSQL·MySQL 에서만 동작하고 pytest-django 가 필요하다.

  ```python
  pytest_plugins = ["sandcorp_kit.core.db_testing"]
  ```

- 확인 도구는 `transaction=True` 시험에서 첫 쓰기 앞에 연다. 블록을 나갈 때 teardown 과 같은 비우기를 돌리므로 블록 안에서 쓴 행은 뒤에 남지 않는다.

  ```python
  from sandcorp_kit.core.db_testing import assert_fast_teardown


  @pytest.mark.django_db(transaction=True)
  def test_order_leaves_no_trace() -> None:
      with assert_fast_teardown():
          place_order()  # 앱의 보통 쓰기
  ```

  실패하면 「처음부터 행이 있던 표를 썼다: …」처럼 표나 문장을 말한다. `KIT_TEST_FULL_FLUSH=1` 로 도는 실행에서는 실패한다.
- 처음부터 행이 있던 표(전역 역할·ContentType·권한·마이그레이션 자료)를 쓰는 시험은 그대로 전체 flush 다.
- `COPY`·DB 드라이버 연결의 직접 쓰기는 추적하지 못한다. 행 수가 달라지면 전체 flush 로 돌아가지만, 처음부터 행이 있던 표를 그렇게 고치면(행 수 같음) 다음 시험에 남는다.

