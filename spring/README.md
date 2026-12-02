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
| `kit-audit` | 감사 로그·보안 기록·해시 사슬·이력 타임라인 |
| `kit-spring-boot-starter` | 자동 구성(`KitAutoConfiguration`·`KitWebAutoConfiguration`·`KitAuthAutoConfiguration`) — 요청 필터(요청 id·테넌트 문맥·실효 스코프)·Bearer 경계·`/kit/audit`·`/kit/perm`·`/kit/auth`·`/oauth` |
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

토큰은 Spring Authorization Server 필터 체인이 아니라 키트 도메인 코드가 서명·검증한다(벡터가 정한 규칙을 그대로 구현하려고 — 서명·검증은 JCA 의 Ed25519·RS256 만). 세션 로그인은 `HttpSession` 위에 얹고, 쓰기 요청은 쿠키 `csrftoken` ↔ 헤더 `X-CSRFToken` 이 같아야 한다(Bearer 요청은 면제).
