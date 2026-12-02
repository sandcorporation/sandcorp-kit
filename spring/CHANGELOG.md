# 변경 기록 — sandcorp-kit (Spring/Kotlin)

## 미출시

- 뼈대(S01, #34): Gradle 다중 모듈(`kr.co.sandcorp.kit:kit-<모듈>`) · 스타터 `kit-spring-boot-starter`(자동 구성·오류 형식 어드바이스) · 적합성 벡터 실행기(`conformance`) · 예제 앱 `example/`.
- 코어 확장(M0.1): `KitSlot`·`KitSlots`·`KitAdapter`·`KitRegistry`·`KitSlotResolver`(공통 해석 경계 ①–⑥) — `core/ext/slot.json`·`registry.json` 등.
- 코어 도메인 도구(M0.2): 오류 갈래·경계(`KitException`·`ErrorBoundary`), 상태 전이표 `StateMachine`, 안전한 외부 HTTP(`Transmitter`·`FakeNetwork`), 운영 설정(`OpsSettingsService`), 이벤트 구독(`@KitSubscriber`·`EventDelivery`·처리 표), `PhoneNumber`.
- 납품 묶음: `./gradlew kitVendor` — 로컬 Maven 저장소(jar·sources jar·POM·Gradle 모듈 메타데이터·체크섬)·전체 소스 tar.gz·`SHA256SUMS`. 의존성 잠금(`gradle.lockfile`)·검증 해시는 `tools/vendor-check.sh` 의 고객 저장소 표본이 strict·`--offline` 으로 확인한다.
- 키트 표 이전(S02, #35): Flyway(`classpath:db/sandcorp-kit`·`kit_flyway_schema_history`) · 표 계약(`spec/schema/tables.json` ↔ `SchemaContractTest`).
- 코어 테넌트(S02): `Tenant`·`Membership`·`Principal`·테넌트 문맥(`TenantRuntime`·요청 해석 `TenantService.resolve`) · 교차 테넌트 거부(`TenantScoped` Hibernate 필터 + `TenantGuard` + `Scoped`) · 목록 쿼리·필드 공개(`ListSpec`, `@ReadScope`·`@Secret`) · `Scopes`.
- 테넌트 바인딩(S02): `SlotBindings.bind()`·`unbind()`(경계 ①–⑤, 거부는 `invalid_binding` 400·`account_not_allowed` 403 + 보안 기록)·해석이 문맥 테넌트의 `SlotBinding` 을 먼저 읽는다(`core/ext/bindings.json` 12사례).
- 감사(S02): `kit-audit` — 업무 변경 감사(같은 트랜잭션)·보안 기록(별도 연결, 같은 요청의 같은 거부 1건)·`track`(Hibernate 통합기)·해시 사슬·끊김 검사·이력 타임라인 `GET /kit/audit/<type>/<id>/`.
- 권한(S02): `kit-perm` — 역할·배정·보호 규칙(위임 상한·자기 역할·owner 전용·마지막 owner 잠금)·객체 규칙 짝(`PermRules`)·`Perm.check`/`filter`/`require`·`@RequireScope`·`KitPermissionEvaluator`·`/kit/perm/*`.
- 인증(S03, #36): `kit-auth` — 세션 로그인(실패 잠금·TOTP 기기·재설정·최근 인증·비밀번호 변경 시 리프레시 패밀리 폐기) · 소셜 로그인(구글 OIDC·카카오·네이버, `ExternalIdentity` 연결·해제) · 인가 서버(인가 코드+PKCE·`resource` 결속·grant 판 `gv`·리프레시 회전과 재사용 감지·ID 토큰·서명 키 회전/폐기·CIMD 클라이언트) · 자원 서버(액세스 토큰 검증·JWKS 캐시·`scope_map`·연합 주체 `FederatedSubject`·`FederatedClient`·`ClientRoleAssignment`·보호 자원 메타데이터). JWT 는 JCA 로 직접(Ed25519·RS256). 스타터가 `sandcorp.kit.auth.*` 로 조립하고 `/kit/auth/*`·`/oauth/*`·`/.well-known/*` 를 연다.
- MCP(S04, #37): `kit-mcp` — Streamable HTTP 한 엔드포인트(판 협상·배치·Origin·본문 상한·`aud`·스코프 도전 403)·도구 등록부(`Tool`·`ArgSpec`·`McpTools`)·재확인 `confirm_token`(HMAC·1회·300초)·`confirm=app`·감사(`AUDIT_ARGS`·`AUDIT_READ_TOOLS`·`CALL_AUDIT`)·주체 해석기·사람 승인 도구의 승인 큐 자리(`ProposalQueue`)·모델 도구 `ModelToolset`(JPA + `ListSpec.runKeyset` keyset cursor). 스타터가 `sandcorp.kit.mcp.*` 로 조립하고 `/mcp` 를 연다. 표 `kit_mcp_usedconfirmtoken`(V5).
- 인증 규약 따라잡기(사슬 V, #158): 인가 서버의 `resource` 선택(token 은 선택·주면 정확히 하나)·리프레시 회전 유예 `refresh-reuse-grace`(후속 토큰은 옛 토큰에서 HMAC 으로 정해져 같은 값을 다시 준다)·자원 서버의 발급자별 `typ` 허용 값(대소문자 무시·`application/` 접두·`typ` 헤더 없음 거부·빈 문자열은 안 본다)·발급자별 `check_nbf`. `ON_BEARER_REJECTED` 훅은 아직 없다.
- 알림(S05, #38): `kit-core` Outbox(전이표 `OUTBOX`·재시도 간격·`SKIP LOCKED` 집기·임대·워커 결과 표·재큐·박동, 표 `V6`) · `kit-notify`(템플릿·메시지·수신 거부·웹훅 엔드포인트 표 `V7`; `NotifyService.send`·광고 정책·EUC-KR 길이·전화 채널 정책·예약 취소/변경; fake·SMTP(`MailTransport`)·솔라피 채널; `notify.send`/`notify.status` 처리기·대체 발송·전달 확인; 솔라피 결과 웹훅) · 스타터 `KitOutboxAutoConfiguration`·`KitNotifyAutoConfiguration`(`sandcorp.kit.notify.enabled`·`sandcorp.kit.worker.enabled`) · 예제의 확정 메일·시작 24시간 전 알림톡.
- 엑셀(S06, #39): `kit-sheets` — `SheetSpec`·`Column`(열 타입 열 가지·`format`/`parse` 훅)·`SheetRegistry` · 내보내기(xlsx SXSSF·CSV UTF-8 BOM/CP949, 수식 방지, 필드 공개, 양식 드롭다운; `ListSpec.export`) · 가져오기(자원 제한·칸 읽기·줄 오류 좌표·미리보기·확정 임대·재검증·`all_or_nothing`/`valid_only`·오류 파일·보관, 전이표 `IMPORT`, 표 `kit_sheets_importjob` `V8`) · 스타터 `KitSheetsAutoConfiguration`(`sandcorp.kit.sheets.enabled`)·`/kit/sheets/*` · 예제의 수강생 일괄 등록·내보내기. Apache POI 5.5.1(고정·잠금).
- AI(S07, #40): `kit-ai` — 실행(제공자 어댑터 anthropic·openai·fake 를 관문 `configured` 전송기로, 용도 경로·대체·불확실 응답은 대체하지 않음, 프롬프트 판 `{{ 변수 }}`·월 예산 예약/정산·15분 넘은 예약 확정, 표 `V9`) · 승인 큐(`Proposals` 제안·승인·반려·실행 직전 검사·임대 재실행·만료, `@Action`→`Action`, 웹 세션만 결정·자기 승인 거부, MCP 사람 승인 도구 `McpProposals`) · 자동화 규칙(`Rules` 조건 연산자·걸림 dedupe·연쇄 상한·auto 경로·자동 자격 재확인) · AI 초안 표시(`Authored`) · `/kit/ai/*`(실행 기록·예산·제안·규칙·연결) · 스타터 `KitAiAutoConfiguration`(`sandcorp.kit.ai.*`·매분 워커). 예제: 문의 답장(AI 초안→승인→메일)·대시보드 요약.
- 화면 넷(S08, #41): 예제 앱이 같은 UI 의 화면 넷(대시보드·예약 목록·예약 상세·자동화)이 부르는 JSON 을 낸다 — `GET /api/dashboard`(숫자 넷·이달 추이·할 일·오늘 요약)·`GET /api/bookings`(목록 쿼리)·`GET /api/bookings/{id}`·`POST /api/bookings/search`(자연어 → 목록 인자)·`GET·POST /api/bookings/{id}/next[/{key}]`(AI 다음 행동 → 승인 대기 초안)·`POST /api/dashboard/summary` — 와 데모 자동화 규칙 넷(`BookingAutomation`: 신규 예약 분류·미납 독촉·결석 연락·일일 요약, 표 `V7`). 주기 트리거(`booking.unpaid`·`booking.daily`)는 jobs Spring판이 없어 `fireUnpaid`·`fireDaily` 를 부르는 쪽이 주기를 정한다. `kit-ai` 는 트랜잭션 밖(워커·HTTP)에서 부르면 깨지던 자리를 고친다(`fresh` 의 `refresh`, `Proposal.rule` 지연 참조, `Authored.mark`, `Rules.setRule`).
- 따르는 규약 판: `spec` 현행(벡터 `spec/vectors/`). 판 번호·태그는 첫 납품 전까지 없다.

### 올릴 때

- 첫 판 전까지 해당 없음.
