# sandcorp-kit — Spring(Kotlin)

`kr.co.sandcorp.kit:kit-<모듈>` — Gradle 다중 모듈. 규약·적합성 벡터는 `../spec/`, 동작의 참고 구현은 `../django/`.

```sh
./gradlew build                    # 빌드·시험·벡터 (JDK 21 toolchain)
./gradlew :kit-core:test --tests '*PhoneVectorsTest*'
./gradlew :example:test --tests '*BookingScenarioTest*'   # 담당 강사 수정 → 감사 타임라인, 다른 강사 거부 + 보안 기록
./gradlew :example:bootRun         # 예제 앱(H2 메모리)
./gradlew kitVendor                # 납품 묶음 → build/vendor/{maven,src,SHA256SUMS}
tools/vendor-check.sh              # 묶음만으로(샌드코프 저장소 없이) 고객 저장소 표본이 빌드·시험되는지
./gradlew resolveAndLockAll --write-locks   # 의존성을 바꾼 뒤 gradle.lockfile 갱신
```

| 모듈 | 내용 |
|---|---|
| `kit-core` | 오류·전이표·Slot/Adapter/Registry·바깥 HTTP 관문·운영 설정·이벤트 구독·전화번호·테넌트 문맥·테넌트 바인딩·목록 쿼리·키트 표 이전(Flyway) |
| `kit-perm` | 스코프·역할·객체 규칙·`@RequireScope`·`PermissionEvaluator` |
| `kit-auth` | 세션 로그인·소셜·인가 서버·자원 서버(키트 도메인 코드, JWT 는 JCA) — HTTP 는 스타터가 얹는다 |
| `kit-mcp` | MCP 서버(Streamable HTTP 전송·도구 등록부·재확인·감사·모델 도구) — 서블릿을 모르는 핵심, HTTP 는 스타터가 얹는다 |
| `kit-ai` | AI 실행(제공자·프롬프트 판·월 예산)·승인 큐·자동화 규칙 — HTTP·워커는 스타터가 얹는다 |
| `kit-audit` | 감사 로그·보안 기록·해시 사슬·이력 타임라인 |
| `kit-spring-boot-starter` | 자동 구성(`KitAutoConfiguration`·`KitWebAutoConfiguration`·`KitAuthAutoConfiguration`·`KitMcpAutoConfiguration`) — 요청 필터(요청 id·테넌트 문맥·실효 스코프)·Bearer 경계·`/kit/audit`·`/kit/perm`·`/kit/auth`·`/oauth`·`/mcp` |
| `conformance` | `spec/vectors/` 읽기·실행 도우미(시험 전용, 납품 안 함) |
| `example` | 예제 앱 — 데모 백엔드, 시나리오 시험 `ScenarioTest` |
| `vendor-check` | 고객 저장소 꼴 표본(잠금·검증 해시) |

의존성 판은 `gradle/libs.versions.toml` 한 곳에서 고정하고 `gradle.lockfile` 로 잠근다. 고객 저장소는 `maven { url = uri("vendor/maven") }` 로 키트를, 공개 저장소로 나머지를 받는다.


## 키트 표(Flyway)

키트 표는 버전 붙은 SQL 이전(`classpath:db/sandcorp-kit`, 각 모듈 jar 가 자기 파일을 낸다)으로 만든다. 시작 때 JPA 보다 먼저 적용되고 이력 표는 `kit_flyway_schema_history` 로 고객 앱의 `flyway_schema_history` 와 따로다. 앱은 `spring.jpa.hibernate.ddl-auto=validate` 로 둔다. 모듈을 나중에 더하면 그 모듈의 이전이 다음 시작 때 적용된다(`outOfOrder`).

고객 앱이 자기 Flyway(`spring-boot-starter-flyway`, 기본 위치 `db/migration`)를 함께 쓰면 키트 이전이 **먼저** 돈다 — 앱 이전이 `kit_core_tenant` 같은 키트 표를 외래키로 가리킬 수 있게 한다. 키트 표가 이미 있어 스키마가 비어 있지 않으므로 앱 Flyway 는 기준선 0 에서 시작해야 한다:

```yaml
spring.flyway.baseline-on-migrate: true
spring.flyway.baseline-version: "0"
```

앱 이전 파일을 `db/migration/` 밖의 키트 위치와 겹치게 두지 않는다(Flyway 는 `db/migration` 의 하위 폴더까지 읽는다 — 키트 위치가 `db/migration` 밖인 까닭). 키트가 Flyway 를 못 쓰는 앱은 `sandcorp.kit.schema.enabled=false` 로 끄고 `src/main/resources/db/sandcorp-kit/*.sql` 을 자기 도구로 적용한다. PostgreSQL 은 `flyway-database-postgresql` 이 런타임에 들어 있다. 표·열·제약은 Django 판과 같고(`spec/schema/tables.json`), `SchemaContractTest` 가 이전 결과를 그 파일과 맞춘다.


## 인증(`kit-auth`)

`sandcorp.kit.auth.server-secret` 이 있으면 켜진다(`key-encryption-key`·`modes`·`issuer`·`resources`·`trusted-issuers`·`protected-paths`·`providers.<제공자>.client-id`·`client-secret` — 키는 `spec/modules/auth.md` 「설정」과 같다). 앱이 내는 것:

- `UserDirectory` 빈 — 앱의 사용자 표를 키트 로그인에 보이는 창구(`byId`·`byUsername`·`byEmail`·`checkPassword`·`setPassword` …). 예: `example` 의 `ExampleUsers`.
- (선택) `SocialFirstLogin`·`FederatedFirstLogin`(가입 정책, 후자는 멱등), `ResetMailer`(재설정 링크 메일), `KitSessionUser`(키트 세션이 아닌 로그인 길).

`sandcorp.kit.auth.refresh-reuse-grace`(0~300초)가 양수면 리프레시 회전 직후 같은 옛 토큰의 재전송을 재사용으로 보지 않고 같은 후속 토큰을 돌려준다(네트워크 재시도 대비). 외부 발급자(`trusted-issuers[i]`)마다 `typs`(받을 `typ` 값 목록)·`check-nbf` 를 줄 수 있다.

토큰은 Spring Authorization Server 필터 체인이 아니라 키트 도메인 코드가 서명·검증한다(벡터가 정한 규칙을 그대로 구현하려고 — 서명·검증은 JCA 의 Ed25519·RS256 만). 세션 로그인은 `HttpSession` 위에 얹고, 쓰기 요청은 쿠키 `csrftoken` ↔ 헤더 `X-CSRFToken` 이 같아야 한다(Bearer 요청은 면제).

## MCP(`kit-mcp`)

`sandcorp.kit.mcp.resource`(토큰 `aud` 가 정확히 이것 — 인가 서버의 `resources` 에도 넣는다)가 있으면 켜지고 `/mcp`(`sandcorp.kit.mcp.path`)가 열린다. 키트 Bearer 경계가 토큰·`aud`·테넌트·실효 스코프(토큰 ∩ 역할)를 정하고 `/mcp` 가 그 주체로 도구를 부른다. 앱이 내는 것:

- `McpTools` 빈 — 도구 묶음. 예: `ModelToolset(em, Booking::class.java, 목록 정의, scopes, signer, transactions, writeFields = …, update = 서비스 함수, confirm = setOf("update"))` 가 `list_`·`get_`·`update_` 를 만든다(`example` 의 `BookingMcpTools`). 직접 쓰는 도구는 `Tool(name, scope, args = listOf(ArgSpec(…)), …) { ctx, args -> … }`. 도구는 트랜잭션으로 감싸지 않는다 — 쓰기는 업무 서비스 함수가 자기 트랜잭션을 연다.
- (선택) `PrincipalResolver`(앱이 인증을 이미 끝낸 요청), `CallAudit`(호출 감사 대체), `ProposalQueue`(사람 승인 도구, ai 모듈).
- `ConfirmTokens.purgeUsed()` — 만료가 지난 확인 토큰 기록을 지운다(주기 작업은 앱이 건다).


## AI(`kit-ai`)

`sandcorp.kit.ai.enabled=true` 로 켠다(`routes`·`prices`·`krw-per-usd`·`monthly-limit-krw`·`budget-tz`·`max-tokens`·`store-input`·`rule-max-depth`·`proposal-ttl-hours`·`execute-lease-seconds`·`labels`·`workers-enabled` — 뜻은 `spec/modules/ai.md` 「설정」과 같다). 제공자는 자리 `ai.provider` 로 해석한다(계정 `sandcorp.kit.adapters."[ai.provider]".anthropic.default.options.API_KEY` 따위, 시험은 `fake`). 앱이 내는 것:

- 동작 — `ActionRegistry` 에 `Action("inquiry.reply", scope, execute = { ctx, payload -> … }, target = …, preview = …, draftField = "body", approval = "human")`. 실행은 같은 `ctx.executionKey` 로 다시 불려도 외부 효과가 한 번이어야 한다(알림은 `idempotencyKey` 에 키를 넣는다).
- 프롬프트 기본 판 — `Prompts.default(DefaultPrompt("reply.inquiry", "…{{ 변수 }}…"))`.
- 호출 — `AiService.run(principal, "summary.daily", variables, inputRef)` → `raiseFor(run)`, 초안은 `Proposals.propose(principal, action, payload, draftText = …, aiRun = run)`.
- 규칙 — `Rules.saveRule(owner, …)`(owner 스코프 안·auto 는 웹 세션만)·`Rules.fire("booking.created", fields, dedupe)`(업무 트랜잭션 안). 매분 워커가 걸림 처리·제안 만료/실행 이어 하기, 5분마다 15분 넘은 예약을 확정한다.
- 사건 — Spring `KitAiEvent(name, id)`(`ai.run.completed`·`ai.proposal.created|decided|executed`·`ai.rule.toggled`).
- HTTP `/kit/ai/*` — 실행 기록·예산·제안(결정은 키트 웹 세션 + 최근 인증)·규칙·연결. MCP 사람 승인 도구는 `McpProposals` 가 `ProposalQueue` 로 제안만 만든다.

## 예제 앱 화면(S08)

`example/` 는 같은 UI(`@sandcorp-kit/ui`)의 화면 넷이 부르는 JSON 을 낸다 — `GET /api/dashboard`·`POST /api/dashboard/summary`·`GET /api/bookings`(목록 쿼리)·`GET /api/bookings/{id}`·`POST /api/bookings/search`·`GET·POST /api/bookings/{id}/next[/{key}]`와 자동화 화면의 `/kit/ai/*`. 데모 자동화 규칙 넷은 `BookingAutomation.installRules(owner)` 로 깐다(owner = 원장 웹 세션). 예약 저장 직후 규칙은 `BookingCreatedListener`(JPA `@PostPersist`)가 커밋 직전 같은 트랜잭션에서 걸고, 주기 트리거는 `fireUnpaid(at)`·`fireDaily(day, dedupe)` 를 부르는 쪽(앱의 스케줄러)이 정한다. 시나리오 시험은 `ScreensScenarioTest`.
