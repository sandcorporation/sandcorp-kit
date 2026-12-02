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
- 따르는 규약 판: `spec` 현행(벡터 `spec/vectors/`). 판 번호·태그는 첫 납품 전까지 없다.

### 올릴 때

- 첫 판 전까지 해당 없음.
