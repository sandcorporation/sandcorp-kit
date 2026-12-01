# sandcorp-kit 설계 명세

- 저장소: `sandcorporation/sandcorp-kit` (비공개)
- 판: **확정** (2026-12-01, 적대적 리뷰 1·2·3·4판(4판 「통과」)과 대표 결정 D1–D5(항목 77) 반영 — 끝 절 「리뷰 반영 기록」) M0.2·6.2b(D7)는 **초안**(적대 리뷰 전).
- 범위: 핵심 3 + 1차 5 + 2차 6 + 바탕 1 = 모듈 15
- 구현 순서: Django → Spring(Kotlin) → Rust(의뢰 올 때)

## 0. 원칙

| 원칙 | 내용 |
|---|---|
| 고객 서버 안에서 돈다 | 키트는 고객 저장소에 들어가는 라이브러리. 샌드코프 서버·계정·키에 실행 중 의존하지 않는다(빌드 때도 — 9절 납품 묶음). |
| 외부 서비스는 고객 명의 | LLM 키·PG 상점·알림톡 발신 프로필·S3 버킷은 고객 계정. 키트는 어댑터만. |
| 규약이 정본 | `spec/`의 데이터 모델·인터페이스·이벤트·오류 형식이 정본. 언어 구현은 `spec/vectors/`의 적합성 시험을 통과해야 한다. |
| 단일 테넌트가 기본 | 외주 대부분은 회사 하나. `tenancy = single`이면 기본 테넌트가 자동으로 있고 모든 API가 그대로 돈다. 다중 테넌트는 설정 하나로 켠다. |
| 모듈은 켜고 끈다 | 필요한 앱만 `INSTALLED_APPS`에 넣는다. 무거운 의존성(openpyxl·WeasyPrint·boto3·LLM SDK)은 extras. |
| 외부 연동마다 가짜 | 모든 어댑터에 `fake` 구현. 시험·데모는 외부 계정 없이 돈다(대표 결정 D3). HTTP 어댑터 시험은 공식 문서 예시로 만든 응답 고정본을 가짜 HTTP 서버로 재생한다. 실계정이 필요한 시험(실발송·실결제 샌드박스·실소셜 로그인·실 LLM 호출)은 K 티켓의 완료 조건에 넣지 않고, 계정이 생긴 뒤의 실연동 티켓(L01–L05)으로 분리한다. |
| 시각·난수 주입 | `Clock`·`Ids`를 주입받는다(authkit 방식). 시험은 `FixedClock`. |

## 1. 저장소 구조

```
spec/                 언어 중립 규약
  modules/<모듈>.md   데이터 모델·인터페이스·이벤트
  vectors/<모듈>/*.json  적합성 시험 벡터(입력→기대 출력)
  openapi/            HTTP 규약(목록 쿼리·오류·AI 승인·엑셀 가져오기)
  events.md           이벤트 이름·본문 목록
django/               Python 배포물 sandcorp-kit (src/sandcorp_kit/<모듈>/)
  example/            데모 프로젝트(booking-settlement)
spring/               Gradle 다중 모듈 kr.co.sandcorp.kit:kit-<모듈>
rust/                 자리만(README)
ui/                   npm @sandcorp-kit/ui (React + Tailwind)
ops/                  배포 템플릿(django/, spring/)
tools/                납품 묶음 스크립트(kit-vendor)
```

`ui/`·`ops/`·`tools/`는 언어 폴더 밖에 둔다 — UI는 HTTP 규약에만 묶이고, ops·tools는 언어별 하위 폴더를 가진다.

## 2. 기존 자산

### 2.1 sandcorp-authkit (sandcorp-auth `clients/python`, 현재 태그 `authkit-v0.3.0`)

| 모듈 | 가져다 쓸 것 | 다른 점 |
|---|---|---|
| `tokens` | JWT 검증 순서(T1–T10 → 훅 → 스코프), `JwksCache`(TTL·재조회 간격·실패 시 옛 키 유지), `Clock` 주입, `TokenRejected`/`InsufficientScope` 구분 | authkit은 issuer가 sandcorp-auth 하나이고 `acct`·`amr: fed`·`owner_only`처럼 샌드코프 계정 체계를 안다. 키트는 issuer·계정 규칙을 설정으로 받는다. |
| `resource` | RFC 9728 메타데이터·경로 계산·`WWW-Authenticate` 문자열 | 그대로 이식 |
| `django` | `BearerConfig`(값 또는 인자 없는 함수), `require_bearer`, ninja `BearerAuth`, 401/403/503 응답 표 | 키트는 bearer 결과를 `Principal`(코어)로 바꿔 perm에 넘긴다. |
| `login` | PKCE·state·nonce·600초 만료·`SessionAttemptStore`·`exchange_code`·`verify_id_token` | authkit은 sandcorp-auth만 상대. 키트는 제공자마다 기능을 선언한다(`ProviderCaps(oidc, pkce, nonce)`) — 구글: OIDC(PKCE·nonce·ID 토큰 RS256 검증), 카카오: OAuth 2.0 + 사용자 API(PKCE), 네이버: OAuth 2.0 접근 토큰 + 프로필 API `/v1/nid/me`(state만, ID 토큰·nonce·PKCE 없음). sandcorp-auth `services/social_providers.py`의 구글/카카오 분리 방식을 따른다. |
| `testing` | `FixedClock`, `SigningKey`, `FakeJwks`, `FakeTokenEndpoint` | 키트 `testing`의 바탕. 가짜 카카오·네이버·구글을 더한다. |

**의존하지 않고 이식한다.** authkit은 Python 3.14 전용이고 비공개 sandcorp-auth 저장소의 git 의존성이라, 고객 납품물이 그 저장소를 볼 수 없다. 코드를 키트로 옮기고(같은 소유, 출처 주석) 키트 하한(3.12)에 맞춘다. 원칙 「설정은 함수 인자로만」은 저수준 함수에 남기고, Django 앱 층은 `SANDCORP_KIT` 설정 하나를 읽는다.

### 2.2 sandcorp-auth 서버 (`backend/oauth`, authlib 1.9)

| 가져다 쓸 것 | 키트에서 |
|---|---|
| `Resource`·`Scope`·`Client`·`Consent`·`AuthorizationCode`·`RefreshTokenFamily`·`SigningKey`·`WebhookDelivery` 모델 | `kit_auth` 인가 서버 모델의 원형. `Resource`는 고객 서버 하나면 기본 1개. |
| 리프레시 토큰 패밀리(재사용 감지 시 패밀리 폐기) | 그대로 |
| CIMD 클라이언트(claude.ai `oauth/mcp-oauth-client-metadata`) | MCP 커넥터 연결용으로 그대로 |
| 외부 신원 규칙(제공자 `sub` 정의, 자동 병합 없음, 마지막 신원 해제 금지, 같은 이메일 경고) | `ExternalIdentity` 규칙 그대로. 제공자는 google·kakao·**naver**(github 대신 기본). |
| 웹훅 대기열·HMAC 서명·8회 재시도 | 코어 `Outbox` 재시도 규칙의 원형 |
| 대표/일반 사용자, TOTP, 약관 동의, 탈퇴 | 가져오지 않는다(샌드코프 고유). 약관 동의·탈퇴는 privacy 확장 지점으로만. |

### 2.3 sandcorp-flow MCP (`backend/apps/mcp`)

| 파일 | 구조 | 키트에서 |
|---|---|---|
| `protocol.py` | `initialize`·`ping`·`tools/list`·`tools/call`, JSON-RPC 오류는 200+`error`, 도구 실패는 `result.isError` | `kit_mcp.protocol` |
| `registry.py` | `register(args 모델)` 데코레이터, `ToolContext`, `ToolError(code, message)`, 도구 주석 | `@tool` + `ModelToolset` |
| `access.py` | 테넌트 인자 → 멤버십 해석 → 도구 권한 | perm 위임으로 일반화 |
| `confirm.py` | 2단계 `confirm_token`: (도구·테넌트·sub·인자 해시)에 묶인 서명, TTL 300초, 1회 사용, 사용 기록 정리 | 그대로 일반화 |
| `audit.py`·`models.McpAuditEvent`·`prune_mcp_audit` | 호출 감사·보관 정리 | `kit_audit`에 합친다(출처 `mcp`) |

flow 운영에서 나온 관찰을 규약에 반영: 자기 요청 승인 금지(self_approval), 사설 IP URL 거부, 빈 문자열과 null 구분, 클라이언트가 쓰기 도구를 승인 없이 연속 실행함 → 2단계 토큰으로는 막지 못하므로(flow `confirm.py`도 「사람이 확인했는지 알 수 없다」고 적음) 되돌리기 어려운 도구는 M3 「사람 승인 필요 도구」로 승인 큐를 거친다.

### 2.4 데모 시안 (`business/kmong/demo-mockups/BRIEF.md`)

| 시안 요소 | 받치는 모듈 |
|---|---|
| 타입 다섯 토큰·뼈대 | ui 토큰·`AppShell` |
| `list`: 검색·필터·상태 배지·선택·엑셀 내보내기·페이지·AI 분류·자연어 검색 | core 목록 규약, ui `DataTable`·`FilterBar`, excel, ai |
| `detail`: 수정 폼(필수·칸 오류)·처리 이력 타임라인·AI 추천 다음 행동 | ui `Form`·`Timeline`, audit, ai |
| `dashboard`: 숫자 4·추이 차트·할 일·AI 요약 | ui `StatTile`·`TrendChart`, ai |
| `automation`: 연결 목록(상태·권한 범위)·규칙 카드(트리거→AI 판단→행동, 켜기/끄기, 실행 수)·실행 기록(자동/승인 대기/실패, 승인·반려)·「AI 초안」 배지 | mcp·auth 연결, ai 규칙·승인 큐, ui 자동화 컴포넌트 |

## 3. 모듈 목록

| # | 모듈 | Django 앱 | 단계 | extras |
|---|---|---|---|---|
| M0 | 코어(테넌트·주체·목록·대기열) | `sandcorp_kit.core` (`kit_core`) | 바탕 | — |
| M1 | 권한 | `sandcorp_kit.perm` (`kit_perm`) | 핵심 | — |
| M2 | 인증 | `sandcorp_kit.auth` (`kit_auth`) | 핵심 | `[auth]` authlib, pyjwt[crypto] |
| M3 | MCP 래퍼 | `sandcorp_kit.mcp` (`kit_mcp`) | 핵심 | `[mcp]` pydantic, pyjwt[crypto](자원 서버 검증 — authlib 없이) |
| M4 | 감사 로그·변경 이력 | `sandcorp_kit.audit` (`kit_audit`) | 1차 | — |
| M5 | AI 실행·승인 큐 | `sandcorp_kit.ai` (`kit_ai`) | 1차 | `[ai]` httpx (SDK 없이 HTTP) |
| M6 | 알림 발송 | `sandcorp_kit.notify` (`kit_notify`) | 1차 | `[notify]` httpx |
| M7 | 엑셀 가져오기·내보내기 | `sandcorp_kit.sheets` (`kit_sheets`) | 1차 | `[sheets]` openpyxl |
| M8 | 관리자 UI 키트 | `ui/` npm `@sandcorp-kit/ui` | 1차 | — |
| M9 | 결제 PG·정산 | `sandcorp_kit.payments` (`kit_payments`) | 2차 | `[payments]` httpx |
| M10 | 문서 PDF·전자서명 | `sandcorp_kit.documents` (`kit_documents`) | 2차 | `[documents]` weasyprint |
| M11 | 파일 저장소 | `sandcorp_kit.storage` (`kit_storage`) | 2차 | `[s3]` boto3 |
| M12 | 예약 작업 | `sandcorp_kit.jobs` (`kit_jobs`) | 2차 | — |
| M13 | 개인정보 보호 | `sandcorp_kit.privacy` (`kit_privacy`) | 2차 | `[privacy]` cryptography |
| M14 | 납품 운영 템플릿 | `ops/` + `sandcorp_kit.core` 상태 엔드포인트 | 2차 | — |

공통 Django 하한: Python ≥ 3.12. 지원 행렬(Django 공식 DB 지원표 기준)과 CI 조합:

| Django | PostgreSQL | MySQL | MariaDB | CI 조합 |
|---|---|---|---|---|
| 5.2 LTS | 14+ | 8.0.11+ | 10.5+ | Py 3.12 × PG 14, Py 3.13 × MySQL 8.0 |
| 6.0 | 14+ | 8.0.11+ | 10.6+ | Py 3.13 × PG 16 |
| 6.1 | 15+ | 8.4+ | 10.11+ | Py 3.14 × PG 17, Py 3.14 × MySQL 8.4 |

PostgreSQL 우선, SQLite는 단위 시험만(`SKIP LOCKED`·잠금 시험은 PG에서). MariaDB는 지원표에만 있고 CI는 고객 요구 시 더한다. API 층은 첫 판에 django-ninja(authkit·flow와 같음) 어댑터 하나만 둔다. DRF 어댑터는 DRF를 쓰는 고객 납품이 생길 때 더한다 — 핵심 로직은 프레임워크 중립 서비스 함수라 어댑터만 늘면 된다.

설정은 하나:

```python
SANDCORP_KIT = {
    "TENANCY": "single",            # single | multi
    "CLOCK": "sandcorp_kit.core.clock.SystemClock",
    "AUTH": {...}, "AI": {...}, "NOTIFY": {...}, ...
}
```

---

## 4. 모듈 명세

### M0 코어

**목적**: 모든 모듈이 공유하는 주체·테넌트·목록 규약·내부 대기열.

| 규약 | 내용 |
|---|---|
| `Tenant` | `id`(ULID), `slug`, `name`, `status`(active·suspended), `settings`(JSON) |
| `Membership` | `tenant`, `user_id`, `status`(invited·active·disabled), 역할은 perm이 붙인다 |
| `Principal` | `iss`, `sub`, `user_id`(내부 사용자, 없으면 null), `client_id`, `kind`(user·client·ai·system·job), `tenant_id`, `membership_id`, `scopes`(실효 스코프), `display`, `via`(web·api·mcp·ai·job·import). 모든 서비스 함수의 첫 인자. 사람의 동일성 판단(자기 승인·자기 역할 등)은 `sub`가 아니라 `user_id`로 한다 — 세션·OAuth 토큰·MCP 어느 경로든 같은 사람은 같은 `user_id`. |
| 테넌트 문맥 | `current_tenant()` / `with_tenant(t)`. 다중이면 후보를 서브도메인·헤더 `X-Tenant`·토큰 claim `tenant`에서 **모두** 모은다. 둘 이상이 서로 다르면 400 `tenant_mismatch`(먼저 잡힌 것을 쓰지 않는다). 토큰에 `tenant`가 있으면 그것이 기준이고 헤더·서브도메인은 같을 때만 허용. 세션은 정해진 테넌트에 그 사용자의 `active` 멤버십이 있어야 하고, 없거나 테넌트가 `suspended`면 403 `tenant_forbidden`. |
| `TenantScoped` 모델 | `tenant` FK + 기본 매니저가 문맥 테넌트로 거른다. 문맥 없이 조회하면 예외. 격리 경계는 매니저 하나가 아니라 「교차 테넌트 FK가 생기지 않는다」는 불변식 + 명시적 조회 길이다. `_base_manager`는 거르지 않는다(Django 공식 문서: 이 매니저에서 행을 거르면 불완전한 결과가 나오고, 관계를 거친 조회·역참조·M2M에는 쓰이지도 않는다). 규칙: ① 쓰기 검증 — 저장(`save`·서비스 함수)과 FK 대량 변경(`QuerySet.update(<fk>=…)`·`bulk_update`·`bulk_create`) 모두 FK 대상이 같은 테넌트인지 검사하는 `scoped_update`·`scoped_bulk_*` 헬퍼로만 한다. 이 불변식이 지켜지면 정방향 FK 접근(`booking.course`, base 매니저)과 JOIN 필터(`Booking.objects.filter(course__name=…)`, 기본 매니저가 `Booking`을 거름)는 다른 테넌트 행에 닿지 않는다. 역참조·M2M 관리자는 기본 매니저(거름)를 쓴다. ② 직접 ID 조회는 `get_scoped(model, id)`만. ③ `raw()`·`extra()`·`RawSQL` 금지. ①–③은 키트 자체 AST 검사기 `tools/check_tenancy.py`(CI·pre-commit, Ruff는 사용자 정의 규칙을 지원하지 않아 쓰지 않는다)와 Django 시스템 점검으로 막는다. ④ 워커·작업은 Outbox/작업 행의 `tenant`로 `with_tenant`를 열고 돈다(문맥 없이 시작하면 예외). ⑤ DB 수준 보강(선택): PostgreSQL이면 테넌트 FK를 `(tenant_id, id)` 복합 FK로 걸 수 있는 `TenantForeignKey`. 관리자 전용 우회는 `unscoped()` 하나뿐이며 쓰면 감사에 남는다. |
| 목록 쿼리 | `?q=&filter[<필드>]=<값>&filter[<필드>__in]=a,b&sort=-created_at&page=1&page_size=50` → `{items, total, page, page_size}`. 정렬 끝에 항상 `id`를 붙여 안정 정렬. 허용 필드는 목록 정의에 명시. UI·엑셀 내보내기·MCP 목록 도구가 같은 정의를 쓴다. MCP는 같은 쿼리를 불투명 `cursor`(= 정렬 키 + 마지막 행 `id`의 keyset, base64)로 감싼다. 동시 변경 시 HTTP 쪽(offset)은 중복·누락이 날 수 있음을 규약에 적고, MCP 쪽(keyset)은 정렬 키가 바뀐 행만 빠지거나 다시 보일 수 있다. |
| 필드 공개 | privacy와 무관한 기본 기능. `ListSpec`·`ModelToolset`·`SheetSpec`·감사 직렬화는 선언한 허용 필드만 내보낸다(기본 거부). 필드마다 선택 `read_scope`(예: `student.phone` → `student.read_contact`) — 스코프 없으면 그 필드를 빼고 낸다. `secret=True` 필드(비밀번호·토큰·키 해시, `secret_hash`, 암호문)는 어떤 출력에도 나가지 않고 로그에서도 지운다. 같은 권한을 **검색·필터·정렬·집계에도** 적용한다 — 읽을 수 없는 필드(`read_scope` 미보유·`secret`)는 `q` 검색 대상에서 빠지고, `filter[…]`·`sort`·`group_by`에 쓰면 허용 목록 밖 필드와 똑같이 400 `invalid_filter`(존재 여부를 드러내지 않는다). 관계를 거친 필터(`filter[student__phone]`)도 끝 필드의 권한으로 판단. MCP 목록 도구 인자·엑셀 내보내기 쿼리·AI 자연어 검색(용도 `search`가 만든 필터)도 같은 `ListSpec` 검사를 거친다. privacy 마스킹은 이 위에 얹는 추가 층. |
| 오류 형식 | `{"error": "<code>", "message": "<사람용>", "fields": {"<필드>": ["<code>"]}}`. 401/403은 authkit 표 그대로. 선택 모듈이 없어 못 하는 기능은 501 `feature_unavailable`(`{"module": "<이름>"}`). 예외 갈래(`Rejected`·`NotFound`·`Conflict`·`NotPermitted`·`NeedsHuman`·`Transient`)와 HTTP·MCP·워커 변환은 M0.2 ①. |
| `Outbox` | `id`, `tenant`, `topic`, `payload`, `idempotency_key`, `due_at`, `attempts`, `max_attempts`, `locked_until`, `last_error`, `status`(pending·sending·done·dead·unknown). 행은 업무 변경과 **같은 트랜잭션** 안에서 쓰고(롤백되면 행도 없다), 전송만 커밋 뒤 워커가 한다. 재시도 간격 1·5·15·60·180·360·720분, 8번째 실패에 dead. 상태 전이·임대는 M0.2 ② 전이표. |
| 외부 효과 | 전달 보장은 「최소 한 번」. 워커는 행을 집을 때 `locked_until = now + 임대(기본 5분)`를 걸고 `sending`으로 바꾼 뒤 커밋하고 보낸다. 보낸 뒤 완료 기록 전에 죽으면 임대가 끝난 행을 다시 집는다. 그래서 ① 외부에 `idempotency_key`를 함께 보낸다(지원하는 대행사·PG), ② 지원하지 않으면 다시 보내기 전에 어댑터 `lookup(idempotency_key or provider_id)`로 결과를 재조회하고, 이미 처리됐으면 완료로 기록한다, ③ 재조회도 안 되는 어댑터는 `unknown`으로 두고 사람 확인 대기(운영 알림). 받는 쪽 핸들러도 `idempotency_key`로 중복을 버린다. 처리기 결과의 분류(재시도·dead·`unknown`)는 M0.2 ① 표. |
| 이벤트 | 이름 `<모듈>.<대상>.<과거형>`(예: `ai.proposal.decided`). 동기 신호(같은 트랜잭션)와 Outbox 비동기 둘. 목록은 `spec/events.md`. 비동기 구독(`@subscriber`·`(group, event_id)` 멱등)은 M0.2 ⑤. |
| 워커 | `manage.py kit_worker`: Outbox와 jobs를 `SELECT … FOR UPDATE SKIP LOCKED`로 집어 임대를 건다(위 「외부 효과」). Redis·Celery 없이 DB만. 박동을 `WorkerHeartbeat(worker_id, at)`에 30초마다 쓴다. |
| 상태 | `/healthz`(프로세스), `/readyz`(DB·Outbox 적체·워커 박동 90초 이내). 워커 박동 감시는 워커 밖에서 한다(M14). |

**Django**: `kit_core`. 확장 지점 — 테넌트 해석기(`TENANT_RESOLVERS`), `User` 모델은 고객 것(`AUTH_USER_MODEL`), 목록 정의 `ListSpec(model, search=[...], filters={...}, sorts=[...])`.
**Spring**: `kit-core` 스타터 — `TenantContext`(요청 범위 빈) + Hibernate 필터. 필터는 `find()`(ID 직접 조회)와 JPQL 벌크 쓰기에 걸리지 않으므로 `ScopedRepository.getScoped(id)`가 테넌트를 다시 비교하고, 벌크 쓰기·네이티브 쿼리는 `tenant_id` 조건을 강제하는 헬퍼만 허용(ArchUnit 시험으로 직접 사용 금지). `@Scheduled` 대신 같은 DB 대기열 워커. 우회 시험은 Django와 같은 벡터.
**시험 기준**: 다중 테넌트에서 문맥 없는 조회가 예외 / 테넌트 A 토큰으로 B 행 0건 / 우회 시험 — A 문맥에서 B 행 id로 `get_scoped`·FK 역참조·정방향 FK·`bulk_update`·`QuerySet.update` 모두 0건 또는 예외, 워커가 A 행을 처리하며 B 행에 닿지 않음 / 교차 테넌트 FK 시험 — A 예약의 `course`를 B 수업으로 바꾸는 `save`·`scoped_update`·`scoped_bulk_update` 모두 거부, `QuerySet.update(course=…)` 직접 호출은 `check_tenancy.py`가 CI에서 실패, JOIN 필터 `filter(course__name=…)`로 B 행 0건 / 필드 권한 시험(HTTP·MCP 공통 벡터) — `read_contact` 없는 주체가 `q=0101234`·`filter[phone]=…`·`sort=phone`·`filter[student__phone]=…`를 보내면 검색은 전화 필드를 무시해 결과 건수가 전화 값에 따라 달라지지 않고, 필터·정렬은 400 `invalid_filter`(없는 필드와 같은 응답) / 토큰 `tenant=A` + 헤더 `X-Tenant: B` → 400 `tenant_mismatch` / 멤버십 `disabled` 세션 → 403 / 목록 쿼리 벡터(허용 안 된 필드는 400 `invalid_filter`, 정렬 동률에서 순서 고정) / 허용 목록 밖 필드·`secret` 필드가 목록·MCP·내보내기 어디에도 없음 / Outbox: 롤백된 트랜잭션은 행 0, 업무 커밋 직후 프로세스를 죽여도 행이 남아 다음 워커가 보냄, 송신 성공 후 완료 기록 전 죽임 → 임대 만료 뒤 재조회로 중복 송신 0(fake 어댑터 송신 횟수 1), 8회 실패에 dead, 워커 둘이 같은 행을 집지 않음.
**범위 밖**: 테넌트별 DB·스키마 분리, 메시지 브로커.

### M0.2 코어 도메인 도구 — 오류·전이표·외부 HTTP·운영 설정·구독·전화번호

**목적**: 모듈마다 따로 짜던 여섯 가지 도메인 규칙을 코어에 한 벌 두고, 규칙이 걸려야 하는 **모든 입구**를 표로 고정한다. 대표 결정 D7. 모두 `sandcorp_kit.core` 안(`kit_core`), 표준 라이브러리와 Django만 쓴다 — extras를 끌지 않는다. 이 절은 M0.1(Slot·Registry, D6)보다 **먼저** 구현한다(6.2b → 6.2a). M0.1의 시작 검사 오류는 ① 「설정 오류」 줄을 따르고, M0.1의 `Registry`가 들어오면 이 절의 등록 표(전이표·운영 설정·구독자)를 X03이 `Registry`로 옮긴다.

넣지 않는 것: Repository 계층, 복식부기 원장, rate limit, 선언형 조건(규칙 조건은 M5 그대로), plan-execute-undo.

#### ① 도메인 오류 체계 — `sandcorp_kit.core.errors`

`KitError(message="", *, code=None, fields=None, extra=None)` 아래 갈래 여섯. 모든 키트 오류는 정확히 한 갈래에 속한다. 갈래가 **동작**(HTTP 상태 기본값·MCP 결과·워커 처리)을 정하고, 하위 클래스는 `code`·`status`·`security`만 바꾼다. 응답 모양은 M0 「오류 형식」 그대로.

| 갈래 | 기본 `code`/HTTP | 뜻 | 하위 클래스가 바꿀 수 있는 것 |
|---|---|---|---|
| `Rejected` | `rejected` 400 | 입력·업무 규칙 위반. 같은 입력으로 다시 해도 같다. `fields`에 어느 칸인지 담는다 — `Rejected.at(field, code, message)` | 400·413·422·429·501 |
| `NotFound` | `not_found` 404 | 없는 대상. 다른 테넌트의 행도 이것(존재를 드러내지 않는다) | — |
| `Conflict` | `conflict` 409 | 지금 상태로는 못 한다(전이 불가·남이 먼저 바꿈·이미 함). 다시 읽고 판단하면 달라질 수 있다 | — |
| `NotPermitted` | `forbidden` 403 | 인증·권한·테넌트 경계 거부. 이름은 내장 `PermissionError`(`OSError` 하위)와 겹치지 않게 했다 | 401·403·429, `security` |
| `NeedsHuman` | `needs_human` 500 | 자동으로 더 갈 수 없다 — 결과를 모름(보냈는지 모름), 운영자가 설정·확인해야 함. 실패로 세지 않고 사람 확인 대기로 둔다 | 500·502 |
| `Transient` | `unavailable` 503 | 일시 장애(바깥 서비스·네트워크). 시간이 지나면 될 수 있다. `retry_after`(초, 선택) | 503·429 |

**설정 오류는 갈래 밖이다.** 배포 설정이 틀려 생기는 오류는 `django.core.exceptions.ImproperlyConfigured` 계열로 두고 시작 검사가 잡는다(M0.1 `RegistryConflict`·`DemoModeViolation`, 그리고 이 절의 전이표·운영 설정·구독 선언 오류). 요청 중에 나면 500 `internal_error`(내용을 드러내지 않음)다. `KitError`는 호출자에게 답하는 결과이고, 설정 오류는 고칠 사람이 배포자다.

**변환은 한 곳** — `core/errors.py`의 세 함수만 갈래를 읽는다. 다른 코드가 `isinstance(…, Transient)`로 동작을 고르지 않는다.

| 함수 | 쓰는 곳 | 하는 일 |
|---|---|---|
| `as_kit_error(exc) -> KitError \| None` | 아래 둘, MCP, ninja 어댑터 | `KitError`는 그대로. Django `ValidationError` → `Rejected`(`code=invalid_args`, `message_dict`를 `fields`로), pydantic `ValidationError` → `Rejected`(`loc`를 점 경로 `fields`로), Django `PermissionDenied` → `NotPermitted`, `Http404` → `NotFound`. 그 밖은 `None`(내부 오류) |
| `http_answer(request, error)` | `TenantMiddleware.process_exception`, 키트 ninja 라우터의 예외 처리기 | 상태·본문, `Transient.retry_after`면 `Retry-After` 머리. 신호 `kit_error_answered`(보안 기록) 그대로. 미들웨어는 `KitError`만 바꾼다 — 고객 뷰의 `Http404`·`PermissionDenied`는 Django 기본 처리에 남긴다(고객 HTML 404를 바꾸지 않는다). 키트 ninja 라우터만 Django 예외도 변환한다 |
| `worker_outcome(exc) -> Outcome` | Outbox 워커, `kit_jobs` 실행기, 구독 배달(⑤) | 아래 표 |

| 예외 | HTTP | MCP(`tools/call`) | Outbox 행 | `JobRun` |
|---|---|---|---|---|
| `Rejected`·`NotFound`·`Conflict` | `status`·`code` | `isError` 결과 `{code, message, fields}`, 감사 `tool_error` | 곧바로 `dead`, `failed` 호출 | `failed`, 재시도 없음 |
| `NotPermitted` | 같음(`security`면 보안 기록) | 같음, 감사 `denied` | 곧바로 `dead` + 보안 기록 | `failed` + 보안 기록 |
| `NeedsHuman` | 같음 | 같음 | `unknown`(사람 확인 대기·운영 알림) | `failed`, `error`에 `needs_human:<code>`, 운영 알림 |
| `Transient` | 503(+`Retry-After`) | 같음 + `retry_after` | 재시도 간격대로, 횟수가 다 차면 `dead` | `retries` 안에서 다시 |
| `ImproperlyConfigured` | 500 `internal_error` | `internal_error` | 곧바로 `dead` + 운영 알림 | `failed` + 운영 알림 |
| 그 밖의 예외(버그) | 500(Django 기본) | `internal_error` | 지금처럼 재시도(`Transient`와 같음, `last_error`에 예외 이름) | 지금처럼 `retries` 안에서 다시 |

MCP 전송 층의 401(`WWW-Authenticate`)은 도구 결과가 아니라 HTTP 응답이다 — `Unauthenticated`를 전송 층이 먼저 잡는 지금 동작 그대로.

**지금 오류를 갈래에 놓는 표** (코드·상태는 그대로 — 기존 시험과 `spec/` 오류표가 그대로 맞는다)

| 갈래 | 지금 클래스(`code` 상태) |
|---|---|
| `Rejected` | `InvalidArgs`(invalid_args 400), `InvalidFilter`(400), `InvalidCursor`(400), `TenantError`·`NoTenantContext`(tenant_required 400)·`CrossTenantReference`(400)·`TenantMismatch`(400, security)·auth `TenantRequired`(400), `FeatureUnavailable`(501, `module`), `ConfirmRejected`(invalid_confirm_token 400), `InvalidResetToken`(invalid_token 400), `AmbiguousCredentials`(400), `SocialLoginFailed`(400), `PromptVariableMissing`(400), `AiRefused`(422), `AiBudgetExceeded`(429 — 이번 달 안에는 다시 해도 같다), `FileTooLarge`(413), `TooManyRows`(413), `InvalidFile`(400), `ImportInvalid`(400), sheets `CellError`(줄 오류 — `Rejected` 하위로 바꿔 ⑥ `InvalidPhone`이 그대로 줄 오류가 된다), MCP `ToolError(code, message)` → 없애고 `Rejected(code=…)` |
| `NotFound` | `NotFound`(404), `UnknownProvider`(404) |
| `Conflict` | `ProposalConflict`(409), `CallNotQueued`(409), `ImportState`(409), `AlreadyImported`(409), `RevalidationFailed`(409), `IdentityInUse`(409), `LastIdentity`(409), 새 `IllegalTransition`(②) |
| `NotPermitted` | `Unauthenticated`(401), `InvalidToken`(401), `InvalidCredentials`(401), `ReauthRequired`(401), `IdentityNotLinked`(401), `LoginLocked`(429), `InsufficientScope`(403, security), `TenantForbidden`(403, security), `RoleProtected`(403), `SelfApproval`(403), `SessionRequired`(403), `RuleScopeExceedsOwner`(403) |
| `NeedsHuman` | Outbox `Uncertain` → 없애고 `NeedsHuman`, notify `UncertainError` → 같음, `AiNotConfigured`(500), `PromptMissing`(500) |
| `Transient` | Outbox `Retry` → 없애고 `Transient`, notify `TemporaryError` → 같음, `AiUnavailable`(503), auth `OutboundFailed`·AI `ProviderError`(응답 없음·5xx·429) → ③ `OutboundFailed` |
| (Outbox `GiveUp`·notify `PermanentError`) | 없애고 `Rejected` — 「다시 보내도 소용없음」이 곧 `Rejected`의 뜻 |

`perm.check`가 돌려주는 값 `Denied(reason)`는 예외가 아니라 판단 결과라 그대로 둔다(`require`가 `InsufficientScope`로 바꾼다). 같은 `code`를 두 클래스가 쓰면(`invalid_token`·`tenant_required`) 같은 갈래여야 한다 — 다른 갈래면 시작 검사 오류.

**불변식**: ① 키트 코드는 `Http404`·`PermissionDenied`를 올리지 않는다(ruff `TID251` banned-api) — `NotFound`·`NotPermitted`를 쓴다. ② `KitError` 하위 클래스는 갈래 여섯 중 하나의 하위이고 `KitError`를 바로 상속하지 않는다(시험이 모든 하위 클래스를 훑는다). ③ `spec/modules/core.md` 오류 코드 표의 코드 집합 = 키트에 선언된 `code` 집합(시험이 표를 읽어 대조), 표에 「갈래」 칸을 더한다.

#### ② 상태 전이표 — `sandcorp_kit.core.transitions`

```python
IMPORT = StateMachine(
    ImportJob, field="status", error=ImportState,          # 전이 불가 때 올릴 Conflict 하위(지금 code 유지)
    kinds={"uploaded": OPEN, "validated": OPEN, "committing": LEASED,
           "committed": DONE, "failed": FAILED, "expired": FAILED},
    edges={
        "validate": Edge({"uploaded"}, "validated"),
        "commit":   Edge({"uploaded", "validated"}, "committing", lease=timedelta(minutes=10)),
        "finish":   Edge({"committing"}, "committed"),
        "fail":     Edge({"committing"}, "failed"),
        "expire":   Edge({"uploaded", "validated"}, "expired"),
    },
)
```

| 규약 | 내용 |
|---|---|
| 분류 `kinds` | 상태마다 하나: `OPEN`(기다림)·`LEASED`(임대 중 처리 — 임대 간선의 도착 상태)·`DONE`(정상 끝 — 성공·취소·반려)·`FAILED`(실패 끝 — 오류·만료)·`NEEDS_HUMAN`(사람 확인 대기). **빠짐없이** — `set(kinds) == set(Model.Status)`가 아니면 시작 검사 오류(열거형과 표가 어긋나면 뜨지 않는다). 끝 상태(`DONE`·`FAILED`)에서 나가는 간선은 `manual=True`(관리 명령만 쓰는 간선, 예 Outbox `requeue`)가 아니면 선언 오류 |
| 간선 `Edge(from_, to, lease=None, where=None, manual=False)` | 이름이 있다(`"commit"`). `from_`·`to`는 그 열거형 값만. `where`는 상태 밖 조건(`Q(expires_at__gt=…)`처럼 시각을 받는 함수) |
| `can(current, edge) -> bool` / `check(current, edge)` | 순수(DB 없음). `check`는 안 되면 `error`(기본 `IllegalTransition(Conflict)`, `extra={current, edge}`) |
| `transition(qs, pk, edge, **fields) -> int` | 조건부 UPDATE `WHERE pk=… AND <field> IN from_ AND where` → 바뀐 행 수(0이면 남이 먼저 바꿨거나 상태가 아님). 테넌트 행은 `scoped_update`로(M0 쓰기 검증). `transition_or_raise`는 0일 때 다시 읽어 `NotFound`·`error`를 올린다 |
| 임대 `claim(qs, pk, edge, *, now) -> Claim \| None` | `lease`가 있는 간선만. `WHERE pk AND ((<field> IN from_ AND where) OR (<field> = to AND locked_until < now))` → `<field>=to, locked_until=now+lease, attempts=attempts+1`. 돌려주는 `Claim(row, token=attempts)` |
| 임대 주인 `owned(claim) -> QuerySet` | `pk AND <field> = to AND attempts = token`. 결과는 이것으로만 쓴다 — 임대를 잃은 늦은 워커는 아무것도 바꾸지 못한다(M0 「외부 효과」) |
| 묶음 집기 `claim_batch(qs, edge, *, now, limit)` | 워커용. 같은 조건으로 `SELECT … FOR UPDATE SKIP LOCKED` 뒤 같은 갱신(Outbox·`JobRun`·`RuleRun`) |
| `as_table() -> dict` | `{"model", "field", "kinds": {상태: 분류}, "edges": {이름: {"from": [...], "to", "lease_seconds"}}}`. `spec/vectors/<모듈>/transitions.json`으로 내보내 시험이 같음을 확인하고 Spring이 같은 벡터를 쓴다 |

전이표는 순수하다 — 이벤트(`<모듈>.<대상>.<과거형>`)·감사는 전이를 부른 서비스 함수가 같은 트랜잭션에서 낸다.

**임대를 하나로 합친다(이번에).** 지금 임대 잡기가 다섯 벌이다 — Outbox 워커(`core/worker.py`, `locked_until`·`attempts`), `JobRun`(`jobs/runner.py`, `locked_until`·`attempts`), `RuleRun`(`ai/rules.py`, `lease_until`), `Proposal` 실행(`ai/queue.py`, `lease_until`·`version`), `ImportJob` 확정(`sheets/importing.py`, `select_for_update` 뒤 `locked_until`). 모두 「상태 간선 + 만료된 임대 다시 집기 + 주인 표지로 결과 쓰기」라 ②의 `claim`·`owned`·`claim_batch` 하나로 옮긴다. 이름은 `locked_until`(M0 규약에 이미 공개된 이름), 주인 표지는 `attempts`로 통일한다 — `Proposal`·`RuleRun`의 `lease_until`은 `locked_until`로 이름을 바꾸고 `ImportJob`에 `attempts`를 더한다(마이그레이션, 출시 전이라 호환층 없음). #70의 「임대 네 벌·이름 갈림」은 이 티켓(Y02·Y03)이 맡는다.

**옮길 전이표**

| 모델 | 상태(분류) | 임대 간선 | 지금 전이 코드 |
|---|---|---|---|
| `Outbox` | pending(OPEN)·sending(LEASED)·done(DONE)·dead(FAILED)·unknown(NEEDS_HUMAN) | `pick`: pending → sending | `core/worker.py`·`core/outbox.py` |
| `JobRun` | pending(OPEN)·running(LEASED)·ok(DONE)·failed·timeout(FAILED)·skipped(DONE) | `start`: pending → running | `jobs/runner.py` |
| `ImportJob` | 위 예 | `commit` | `sheets/importing.py` |
| `AiRun` | pending(OPEN)·ok(DONE)·refused·error·budget_exceeded(FAILED) | — | `ai/service.py`·`ai/budget.py` |
| `Proposal` | pending·approved(OPEN)·executing(LEASED)·executed·rejected(DONE)·failed·expired(FAILED) | `execute`: approved → executing(`where` 만료 전) | `ai/queue.py` |
| `RuleRun` | pending(OPEN)·running(LEASED)·done·skipped(DONE)·failed(FAILED) | `run`: pending → running | `ai/rules.py` |
| `Message` | queued(OPEN)·sending(LEASED)·accepted(OPEN — 전달 확인 대기)·delivered·cancelled(DONE)·failed(FAILED)·unknown(NEEDS_HUMAN) | — (Outbox 행이 임대를 갖는다) | `notify/service.py`·`notify/delivery.py`·`notify/webhooks.py` |
| `Payment`(M9, 새로) | M9 상태 그대로 | — (`version` 조건부 저장은 M9) | K26이 처음부터 전이표로 |

**전이 규칙의 입구** — 상태를 바꾸는 길마다 전이표를 거친다. 티켓 완료 조건은 「입구마다 시험」(그 입구로 들어와 표에 없는 전이를 시도하면 거부되고, 경합하면 하나만 이긴다).

| 모델 | 상태를 바꾸는 입구 |
|---|---|
| `Outbox` | 워커 집기(새 행·만료 임대), 처리 결과(①의 표), `lookup` 결과, 관리 명령의 다시 넣기 |
| `JobRun` | 워커 집기, 본문 결과(성공·오류·시간 초과), 부모 실행의 하위 생성·마감, `skipped`(놓친 회차), `schedule_at` 호출 큐(`CallNotQueued`) |
| `ImportJob` | 업로드·검증(HTTP·`kit_sheets`), 확정(HTTP), 확정 실패, 만료 작업 |
| `AiRun` | 한도 예약(`budget_exceeded`), 제공자 응답·거절·오류, 미정산 예약 정리 워커 |
| `Proposal` | 생성(HTTP·MCP·규칙 auto), 승인·반려(HTTP), 실행 집기(워커·즉시 실행), 실행 결과, 만료 스캔 |
| `RuleRun` | 사건·주기 트리거로 생성, 워커 집기, 결과 |
| `Message` | 발송 Outbox 결과, 취소·시각 변경 API, 결과 웹훅 → 재조회, Outbox 지연 상태 조회, 대체 발송 |

**정적 검사** `tools/check_transitions.py`(AST, `check_tenancy.py` 옆, CI·pre-commit): 전이표에 선언된 (모델, 상태 필드)마다, 키트 코드에서 그 필드에 대한 `.update(<필드>=…)`·`scoped_update(…, <필드>=…)`·`<객체>.<필드> = …`·`bulk_update(…, [<필드>, …])`·`create(<필드>=<시작 상태 아닌 값>)`를 막는다. 허용 자리는 `core/transitions.py`·마이그레이션·시험뿐. 검사기는 전이표 선언 파일(`<앱>/states.py`)을 읽어 대상 필드를 안다.

#### ③ 안전한 외부 HTTP(SSRF 관문) — `sandcorp_kit.core.outbound`

```python
reply = fetch(url, method="POST", headers=…, body=…, limits=Limits.API, trust="operator")
# → Reply(status, headers, body). HTTP 상태는 무엇이든 돌려준다(분류는 부른 쪽)
```

| 규약 | 내용 |
|---|---|
| `trust` | `"user"` — 주소가 바깥 입력에서 왔다(CIMD `client_id`, 앞으로 고객이 등록하는 웹훅 주소). https·443만, 공인 주소만, 허용 목록을 보지 않는다. `"operator"` — 주소가 배포 설정에서 왔다(AI `BASE_URL`, 솔라피, 소셜·JWKS issuer). 기본은 똑같이 공인 주소·https만이고, 배포 설정 `SANDCORP_KIT["OUTBOUND"]["ALLOW"]`(출처 `scheme://host:port` 목록)에 있는 곳만 사설 주소·http를 허용한다(같은 compose 안 issuer, 사내 LLM). 허용 목록은 설정에만 있고 DB·테넌트 입력에서 오지 않는다 |
| 주소 검사(홉마다) | 사용자 정보(`user@`) 없음 → 이름을 **한 번** 해석 → 나온 주소가 **모두** 공인이어야 함(하나라도 아니면 거부) → 검사한 IP로 연결하고 TLS SNI·`Host`·인증서 검증은 원래 이름(DNS 재결속 방지). 공인 판정은 지금 CIMD `blocked()` 그대로 — `ipaddress.is_global` 아님·멀티캐스트·IPv4 매핑 IPv6, 더해 NAT64(`64:ff9b::/96`)·6to4(`2002::/16`)에 박힌 IPv4를 다시 판정 |
| 리다이렉트 | 자동 추종 안 함. `limits.redirects`(기본 0)만큼 손으로 따라가며 홉마다 위 검사를 다시 한다. 다른 출처로 넘어가면 `Authorization`·`Cookie` 머리를 뗀다. 303은 GET으로 |
| 한도 `Limits` | `connect`·`total`(전체 마감 — 1바이트씩 흘려도 넘지 않게 소켓 시간 한도를 남은 시간으로 줄임, 지금 CIMD `_DeadlineSocket`)·`max_bytes`·`redirects`·`content_types`. 정해 둔 값: `Limits.METADATA`(3초·5초·64KB·리다이렉트 3 — CIMD·JWKS), `Limits.API`(3초·30초·1MB·0 — 대행사·PG·소셜 토큰), `Limits.LLM`(5초·120초·8MB·0) |
| 프록시 | 환경 변수 `HTTP(S)_PROXY`를 따르지 않는다(지금 `urllib`은 따른다 — 프록시가 검사한 IP 고정을 무력화한다). 출구 프록시가 필요한 고객은 범위 밖(아래) |
| 거부 | `OutboundRefused(Rejected)` `code=outbound_refused`, `extra={"reason": scheme·userinfo·port·dns·private_address·not_allowed·redirect·too_large·content_type·timeout}`. CIMD는 이것을 `invalid_client_metadata`로 감싸 지금 응답을 지킨다 |
| 실패 | `OutboundFailed(Transient)`, `reached: bool`(요청 본문을 다 보냈는가 — 보냈으면 바깥에서 효과가 났을 수 있다). 부른 쪽이 `reached`이고 멱등 키가 없는 POST면 `NeedsHuman`(Outbox `unknown`)으로 바꾼다 |

**관문의 입구** — 키트에서 바깥으로 나가는 HTTP는 모두 `fetch`를 거친다. 티켓 완료 조건은 입구마다 「사설 주소로 해석되는 이름 → `OutboundRefused`, 실연결 0」 시험.

| 입구 | 지금 코드 | `trust`·한도 |
|---|---|---|
| CIMD 메타데이터 문서 | `auth/cimd.py` `SafeFetcher`(관문의 원형 — 여기서 뽑아낸다) | user · `METADATA` |
| 소셜 로그인 토큰·사용자 정보 | `auth/outbound.py` `send_json`(`auth/social.py`) | operator · `API` |
| 자원 서버 JWKS(`TRUSTED_ISSUERS`) | `auth/jwks.py` → `send_json` | operator · `METADATA` |
| AI 제공자(anthropic·openai, `BASE_URL`) | `ai/providers.py` `urllib_transport` | operator · `LLM` |
| 알림 대행사(솔라피 발송·조회·웹훅 뒤 재조회) | `notify/solapi.py` `urllib_transport` | operator · `API` |
| 결제 PG(토스·포트원 승인·조회·취소) — 새로 | M9(K26·K27) | operator · `API` |
| PDF 렌더러의 바깥 자원 | M10 `url_fetcher`는 지금처럼 키트 정적 폴더만, 바깥 URL은 거부(관문도 부르지 않는다) | — |
| 앞으로의 바깥 웹훅 발송(고객 등록 주소) | 없음 — 생기면 | user · `API` |

관문 밖으로 두는 것(이유를 적어 둔다): SMTP(`notify` smtp 채널·`auth/session.py` 재설정 메일 — HTTP가 아니고 주소가 배포 설정 `EMAIL_HOST`뿐), S3(`boto3` — extras 안 SDK가 연결하고 끝점은 배포 설정), MCP·웹훅 **받기**(들어오는 요청).

**시험(실네트워크 없이)**: 이음매 둘 — `Resolver`(이름 → 주소들)와 `Connector`(검사한 IP로 연결해 요청 한 번). `core.outbound.testing.FakeNetwork`가 둘을 함께 바꾼다: 이름별 주소, (IP, 이름, 경로)별 응답 고정본, 호출 기록. 주소 판정 벡터 `spec/vectors/core/outbound-addresses.json`(127.0.0.1·10/8·172.16/12·192.168/16·100.64/10·169.254.169.254·0.0.0.0·::1·fe80::·fd00::·`::ffff:10.0.0.1`·`64:ff9b::a00:1`·`2002:0a00:0001::`·공인 둘). 재결속 시험 — 해석기가 처음엔 공인, 두 번째엔 사설 주소를 주어도 연결은 처음 검사한 IP로 한 번. 리다이렉트 시험 — 공인 → 사설 `Location`은 둘째 홉에서 거부. 실소켓 시험은 하나만: 127.0.0.1 TLS 시험 서버(허용 목록에 넣고)로 IP 고정·SNI·전체 마감(1바이트씩 흘리는 서버)을 확인한다.

**정적 검사**: ruff `TID251` banned-api에 `urllib.request`·`http.client`·`httpx`·`requests`·`urllib3`·`socket.create_connection`·`socket.getaddrinfo`·`socket.socket`을 더하고 `core/outbound.py`만 줄 단위 예외. 문자열 import(`import_module("urllib.request")`)는 `tools/check_clock.py`의 동적 import 목록에 같은 이름을 더해 막는다.

#### ④ 운영 설정 등록부 — `sandcorp_kit.core.ops`

**경계**: `SANDCORP_KIT`(settings.py)는 **배포 설정** — 환경마다 다를 수 있는 것, 비밀, 바깥 주소, 어댑터 바인딩(M0.1), 재시작이 필요한 것. 운영 설정은 **업무 정책값** — 어느 환경에서 돌든 같아야 하고 운영자가 재배포 없이 바꾸며, 누가 언제 무엇을 무엇으로 바꿨는지 남아야 하는 값(예: 예약 취소 마감 시간, 정산 수수료 bp, 광고 발송 금지 시간대). 같은 값을 두 곳에 두지 않는다 — 운영 설정으로 선언한 이름은 `SANDCORP_KIT`에서 읽지 않는다(두 길이 있으면 어느 쪽이 이겼는지 아무도 모른다).

```python
CANCEL_HOURS = ops_setting("booking.cancel_deadline_hours", Int(0, 168), default=24,
                           scope="tenant", label="예약 취소 마감(시간 전)")
CANCEL_HOURS.get()   # 테넌트 값 → 전역 값 → 선언 기본값
```

| 규약 | 내용 |
|---|---|
| 선언 | `ops_setting(name, kind, *, default, scope, label, read_scope=None)`. 이름은 `<모듈>.<…>` 소문자, 앱의 `ops.py`에서 선언(앱 적재 때 모음, 이름 겹침은 시작 검사 오류). 형식 `Int(min, max)`·`Decimal(min, max, places)`·`Bool()`·`Choice(values)`·`Text(max_len)`·`Duration(min, max)`. 기본값도 범위 검사(선언 오류면 시작 검사 오류). **비밀은 선언할 수 없다** — 비밀은 배포 설정에만(M0.1 「비밀은 DB에 두지 않는다」와 같음) |
| 범위 | `scope="global"`(전역 행만) / `"tenant"`(테넌트 행 → 전역 행 → 기본값). 단일 테넌트에서는 기본 테넌트 행 |
| 저장 | `OpsSettings(tenant null\|FK, values JSON, version)` — 범위마다 **행 하나**(`tenant` 유일, 전역은 조건부 유일 제약). 값마다 행을 두지 않는다(읽기가 값 수만큼 늘지 않게) |
| 요청당 한 번 | `ops_scope()` 문맥(ContextVar) 안에서 첫 `get()`이 `WHERE tenant IS NULL OR tenant = <문맥 테넌트>` 한 번으로 두 행을 읽고 그 뒤로는 같은 값을 준다(게으름 — 안 쓰는 요청은 SELECT 0). `TenantMiddleware`가 요청마다, 워커가 Outbox 행·`JobRun`·구독 배달마다 연다. 문맥 밖(관리 명령·셸)은 매번 새로 읽는다. 프로세스 간 캐시는 두지 않는다 — 무효화할 것이 없다. 쓰면 같은 문맥에 바로 보인다(write-through) |
| 저장된 값 다시 검사 | 읽을 때 선언으로 다시 검사한다 — 선언이 좁아져 범위 밖이 된 값은 다음 단계(전역 → 기본값)로 넘어가고 운영 로그·`kit_check` 경고 |
| 바꾸기 | `update_ops_settings(principal, {name: value}, *, tenant, reason)` 하나. 등록부 밖 이름 → `Rejected`(`unknown_setting`, `fields={name: ["unknown"]}`), 범위 밖 → `Rejected`(`invalid_args`, `fields={name: ["out_of_range"]}`) — 하나라도 틀리면 아무것도 바꾸지 않는다. 범위 행을 `SELECT … FOR UPDATE` → `version+1` → 이력 `OpsSettingChange(tenant, name, before, after, actor_user_id, actor_sub, via, reason, at)`(코어 자체 표 — 감사 모듈 없이도 남는다) → 신호 `core.ops_setting.changed`(감사 모듈이 깔려 있으면 `track`으로 `AuditEvent` 1건, 출처는 주체의 `via`) |
| 권한 | 테넌트 범위: 스코프 `kit.settings.update`(perm이 깔려 있으면 `check`, 값마다 `read_scope`가 있으면 그것도). 전역 범위: `system` 주체만 — `manage.py kit_ops set <name> <value> --reason …`. perm이 없으면 HTTP 쓰기는 501 `feature_unavailable`(`module: perm`), 관리 명령은 된다 |
| 보기 | `GET /kit/ops/settings`(값·출처 tenant·global·default·형식·범위), `PATCH`는 위 함수, `kit_ops list` |
| 스냅숏 | 돈·기한에 영향을 준 값은 그 결과 행에 그때 값을 남긴다(예: 정산 행의 `fee_bps`). 값이 바뀐 뒤에도 「왜 이만큼인가」에 답한다 |

**입구**: 값을 바꾸는 길은 `update_ops_settings` 하나(HTTP·관리 명령 둘 다 이것). 직접 `OpsSettings.objects.update`는 `check_transitions.py`와 같은 AST 검사(대상 모델 목록에 `OpsSettings`)가 막는다.

#### ⑤ 이벤트 구독 멱등 — `sandcorp_kit.core.events`

```python
@subscriber("sheets.import.committed", group="demo.welcome_students")
def welcome(event: EventEnvelope) -> None: ...

emit("sheets.import.committed", aggregate=job, payload={"job": job.pk}, signal_kwargs={...})
```

| 규약 | 내용 |
|---|---|
| 관계 | Outbox **위에 얹는다**(대체하지 않는다). Outbox topic 처리기는 「바깥 효과 하나 보내기」(`send`·`lookup`·`failed`), 구독자는 「도메인 사건에 대한 안쪽 반응」. 동기 신호(같은 트랜잭션, 모델 인스턴스를 넘김)는 그대로 두고 `emit`이 함께 보낸다 |
| `EventEnvelope` | `event_id`(ULID), `name`, `tenant_id`, `aggregate`(`"<앱 라벨>.<모델>:<id>"`), `occurred_at`(키트 시계), `schema_version`(기본 1), `payload`(JSON — id만, 개인정보 원문을 담지 않는다), `actor`(`sub`·`kind`·`via`) |
| 이벤트 id 출처 | `emit`이 `new_ulid()`로 만든다. 바깥 사건을 옮기는 경우(PG·대행사 웹훅)는 `emit(…, event_id=<바깥 id에서 정한 값>)`로 넘겨 출처에서 중복을 막는다 |
| 펼치기 | `emit`은 업무 트랜잭션 안에서 그 이벤트의 구독 그룹마다 Outbox 행 하나(topic `core.event`, `idempotency_key = "<group>:<event_id>"`, payload = 봉투 + `group`). 구독자가 없으면 행 0. 나중에 생긴 그룹은 지난 사건을 받지 않는다 |
| 배달 | 워커의 `core.event` 처리기가 `with_tenant`·`ops_scope` 안에서 `transaction.atomic()`을 열고 ① `ProcessedEvent(group, event_id)`를 넣는다 — 유일 제약에 걸리면 이미 처리됨 → 구독자를 부르지 않고 `done` ② 구독자를 부른다 ③ 커밋. 구독자 예외는 처리 표 행까지 함께 되돌리고 ①의 표대로(`Transient`·버그 → 재시도, `Rejected`·`NotFound`·`Conflict` → `dead`) |
| 구독자 규칙 | 구독자의 효과는 DB 쓰기와 Outbox `enqueue`뿐이다(같은 트랜잭션이라 「정확히 한 번」의 DB 효과). 바깥 호출을 직접 하지 않는다 |
| `(group, event_id)` 표 | `ProcessedEvent(group, event_id, tenant, processed_at)`, 유일 `(group, event_id)`. 보관: 30일(`SANDCORP_KIT["EVENTS"]["PROCESSED_DAYS"]`) — 중복은 같은 Outbox 행의 재배달(임대 만료, 최대 재시도 기간 약 22시간)이나 바깥 id 재전송에서만 오므로 30일이면 넉넉하다. 지우기는 코어 워커 단계(하루 한 번) |
| dead | 운영 알림, `manage.py kit_events dead`(목록)·`requeue <outbox id>`(`dead` → `pending`, `attempts` 초기화 — 전이표 간선 `requeue`) |
| 선언 검사 | `spec/events.md`에 없는 이름을 `emit`·`subscriber`하면 시작 검사 오류. `(event, group)` 겹침도 오류 |

**옮길 것**: `spec/events.md`의 이벤트 11개를 보내는 자리(`perm`·`notify`·`jobs`·`ai`·`sheets`의 `Signal.send`)를 `emit`으로 바꾼다 — 동기 신호의 이름·인자는 그대로(받는 쪽 시험 그대로), 봉투 `payload`는 events.md 「본문」의 id 칸만. events.md에 「구독 payload」 칸을 더한다.

#### ⑥ `PhoneNumber` 값 객체 — `sandcorp_kit.core.phone`

| 규약 | 내용 |
|---|---|
| `PhoneNumber.parse(raw) -> PhoneNumber` | 공백·하이픈·점·괄호를 지우고 앞머리 `+82`·`82`·`0082`(뒤 `0` 있든 없든)를 국내로 모은다. 국내: 휴대 `01[016789]`(10–11자리), 서울 `02`(9–10), 지역 `0[3-6][1-5]`(10–11), 인터넷 `070`(11), 대표 `1[5-8]xx`(8), 안심 `050x`(11–12). `+`로 시작하는 다른 나라는 E.164 길이(8–15자리)만 검사(나라별 번호 규칙은 보지 않는다 — 무거운 번호 자료 라이브러리를 끌지 않는다). 엑셀 숫자 칸에서 앞 `0`이 빠진 값(`1012345678`)은 부른 쪽(시트 읽기)이 `0`을 붙여 넘긴다(지금 동작) |
| 여러 번호 거부 | `,`·`;`·`/`·줄바꿈·`|`가 있거나, 구분자를 지운 숫자가 한 번호 길이를 넘으면 `InvalidPhone(Rejected)`(`code=invalid_phone`, `extra={"reason": "multiple"}`). 지금 시트 읽기는 `010-1111-2222 010-3333-4444`를 그대로 받는다(길이를 모르면 원문을 돌려주는 `format_phone`) — 콤마·공백 다중 수신 주입의 길 |
| 값 | `e164`(`+821012345678` — 저장·비교 기준), `kind`(mobile·landline·voip·representative·safe·international), `national()`(`01012345678` — 대행사로 보내는 모양), `formatted()`(`010-1234-5678`, 서울 `02-123-4567`, 대표 `1588-1234`, 나라 밖 `+1 2025550123`), `masked()`(`010-****-5678` — M13 마스킹 벡터와 같은 규칙, 가운데 칸을 `*`로) |
| `PhoneNumberField` | `CharField`(`max_length=16`)에 `e164`로 저장, 읽으면 `PhoneNumber`, 폼·모델 검증은 `parse`. `pii="phone"`(M13)를 기본으로 붙인다 |
| 오류 | `InvalidPhone(Rejected)`, `reason` ∈ empty·chars·length·prefix·multiple |

**전화번호 규칙의 입구** — 번호 문자열이 키트로 들어오는 길마다 `parse`를 거친다. 티켓 완료 조건은 입구마다 「여러 번호·틀린 번호 → `invalid_phone`」 시험.

| 입구 | 지금 | 바꾼 뒤 |
|---|---|---|
| 엑셀 가져오기 `phone` 칸 | `sheets/reader.py` `_phone` + `sheets/cells.py` `format_phone` | `parse` → 줄 오류 `invalid_phone`. 대상 필드가 `PhoneNumberField`면 `e164`, 일반 `CharField`면 `formatted()`(지금 저장 모양 유지) |
| 엑셀 내보내기 `phone` 칸 | `format_phone` | `formatted()`, 파싱 안 되는 옛 값은 원문(내보내기는 거부하지 않는다) |
| 알림 수신자 `notify.send(to=…)`(sms·lms·alimtalk) | 검사 없이 `str` 저장 | `parse` + `kind`가 mobile이 아니면 `Rejected`(`invalid_phone`, `reason=not_mobile`). `Message.recipient`는 `e164`, 대행사에는 `national()` |
| 수신 거부 `OptOut.recipient`·대조 | 원문 문자열 비교 — `010-1234-5678`로 거부해도 `01012345678`로 보내면 통과 | 저장·대조 모두 `e164` |
| 수신자 해석 `recipient_for(user)` | 고객 함수가 문자열을 줌 | 돌려준 값을 `parse` |
| 목록 필터 `filter[<전화 필드>]=…` | 문자열 같음 비교 | `PhoneNumberField`면 값을 `parse`해 `e164`로 비교, 안 되면 400 `invalid_filter` |
| privacy 마스킹 `pii="phone"` | (K30 전) | `PhoneNumber.masked()`, 파싱 안 되는 값은 뒤 4자리만 남기고 모두 `*`(원문을 흘리지 않는다) |
| 전자서명 연락처 코드(M10)·데모 공개 실번호 검사(K33) | (새로) | `parse`·`kind` |

정적 검사 대신 입구 시험으로 막는다 — 번호는 `str`로 오가므로 이름만으로 가를 정적 규칙이 없다. 대신 `format_phone`을 지우고(번호를 다루는 함수는 `core/phone.py` 하나), 시스템 점검이 `pii="phone"`인데 `PhoneNumberField`가 아닌 필드를 경고(`kit_core.W201`)한다.

#### 공통

**extras 경계**: 여섯 모두 `kit_core` 안, 표준 라이브러리(`http.client`·`ssl`·`socket`·`ipaddress`·`contextvars`)와 Django만. 국제 번호 자료(`phonenumbers`)·HTTP 클라이언트(`httpx`)·암호화(`cryptography`)를 쓰지 않는다. 새 표 넷: `OpsSettings`·`OpsSettingChange`·`ProcessedEvent`(그리고 이름 바꾸기 마이그레이션 — `Proposal`·`RuleRun` `locked_until`, `ImportJob.attempts`).

**옮길 때 동작 보존**: 기존 시험은 그대로 통과한다(오류 `code`·HTTP 상태·응답 본문·이벤트 신호 인자·전이 결과 불변). 의도한 동작 변경은 이것뿐이다.

| # | 바뀌는 것 | 이유 |
|---|---|---|
| C1 | Outbox·`JobRun`에서 처리기·본문이 `Rejected`·`NotFound`·`Conflict`·`NotPermitted`를 올리면 곧바로 `dead`/`failed`(지금은 「그 밖의 예외」로 재시도) | 다시 해도 같은 결과를 8번 재시도하지 않는다 |
| C2 | 워커에서 `ImproperlyConfigured`는 곧바로 `dead` + 운영 알림(지금은 재시도) | 설정은 재시도로 고쳐지지 않는다 |
| C3 | MCP `ToolError` 없앰 → `Rejected(code=…)`. 도구 오류 결과에 `fields` 칸이 더해진다 | 오류 형식 하나 |
| C4 | `Transient` HTTP 응답에 `Retry-After`(값이 있을 때) | |
| C5 | AI·솔라피·소셜·JWKS 호출이 사설 주소·http를 거부(허용 목록 `OUTBOUND.ALLOW`에 넣으면 됨), 환경 변수 프록시를 따르지 않음 | SSRF 관문 하나 |
| C6 | `notify.send`가 틀린·여러·휴대 아닌 번호를 쓰기 전에 거부(지금은 대행사에서 실패), `Message.recipient`·`OptOut`이 `e164` | 수신 거부 우회 막기 |
| C7 | 엑셀 `phone` 칸이 여러 번호를 거부하고 `+` 국제 번호를 받음 | 다중 수신 주입 막기 |
| C8 | `Proposal`·`RuleRun.lease_until` → `locked_until`, `ImportJob.attempts` 추가, `ImportJob` 확정 잡기가 `select_for_update` 대신 조건부 UPDATE | 임대 한 벌 |

**Spring**: 이름과 뜻이 같다 — `KitException` 갈래 여섯(`@RestControllerAdvice` 하나가 HTTP로, MCP·워커도 같은 매퍼), `StateMachine<S : Enum<S>>`(+ 같은 `transitions.json` 벡터, 조건부 갱신은 JPQL `UPDATE … WHERE status IN`), `OutboundClient`(JDK `HttpClient` + 직접 해석·IP 고정 — 같은 주소 벡터), `OpsSettings`(요청 범위 빈이 한 번 읽음), `@KitSubscriber(event, group)` + 같은 `ProcessedEvent` 표, `PhoneNumber`(같은 파싱 벡터). ArchUnit이 정적 검사(바깥 HTTP 직접 사용·상태 필드 직접 쓰기)를 맡는다.

**시험 기준**: 오류 — 모든 `KitError` 하위 클래스가 갈래 하나에 속함(훑기 시험), `spec/` 오류표 코드 집합 = 선언 코드 집합, 같은 `Conflict`를 HTTP·MCP·Outbox·`JobRun`에서 올려 409·`isError`·`dead`·`failed`(재시도 0), `Transient`는 재시도 간격대로, Django `ValidationError`·pydantic 오류가 `fields`로 / 전이표 — 열거형에 상태를 더하고 `kinds`에 안 넣으면 시작 검사 오류, `as_table()` = `spec/vectors/<모듈>/transitions.json`, 간선마다 허용·거부 벡터, 두 워커가 같은 행 `claim` → 하나만, 임대 만료 뒤 늦은 주인의 결과 쓰기 0행, 상태 필드 직접 쓰기를 `check_transitions.py`가 잡음(검사기 자체 시험) / 외부 HTTP — 주소 판정 벡터, 입구마다 사설 해석 → `OutboundRefused`·연결 0, 재결속·리다이렉트·전체 마감·크기 한도, 허용 목록의 http 사설 issuer는 통과 / 운영 설정 — 모르는 이름·범위 밖 값 → `Rejected`이고 아무것도 안 바뀜, 한 요청에서 `get()` 열 번 → SELECT 1, 쓰기 뒤 같은 요청에 새 값, 이력 1행 + 감사 1건, 테넌트 A 값이 B에 안 보임, perm 없이 HTTP 쓰기 501 / 구독 — 같은 봉투를 두 번 배달(임대 만료 재집기) → 구독자 효과 1번, 구독자 예외 → 처리 표 행도 없음·재시도, 롤백된 업무 트랜잭션의 `emit` → 행 0, 그룹 둘이면 각자 한 번 / 전화번호 — 파싱 벡터 `spec/vectors/core/phone.json`(국내 종류별·국제·여러 번호·앞 `0` 빠진 숫자·마스킹), 입구마다 `invalid_phone` 시험, 수신 거부를 하이픈 모양으로 걸고 숫자만 모양으로 보내도 발송 0.
**범위 밖**: 출구 프록시 경유(`OUTBOUND.PROXY`), 운영 설정의 비밀 값·화면 편집기(관리 UI는 M8이 나중에), 구독 사건 다시 재생(지난 사건을 새 그룹에 흘리기), 나라별 번호 규칙 검증.

### M1 권한

**목적**: 역할 → 스코프 → 객체 규칙 → 테넌트 순서로 한 함수가 허가를 판단한다.

| 규약 | 내용 |
|---|---|
| 스코프 문법 | `<자원>.<동작>`(예: `booking.read`, `booking.approve`). `booking.*`, `*` 와일드카드. 자원·동작은 소문자 `[a-z_]`. |
| `Role` | `tenant`(null이면 전역 기본), `key`, `name`, `scopes[]`, `system`(기본 역할: owner·admin·staff·viewer). 코드에서 선언하고 마이그레이션으로 동기화, 고객 관리자가 화면에서 복제·수정. |
| `RoleAssignment` | `membership`, `role`, `granted_by`, `granted_at` |
| 실효 스코프 | 사용자 세션: 역할 스코프 합집합. OAuth 토큰(사용자 위임): 토큰 스코프 ∩ 그 사용자의 현재 역할 스코프(위임은 권한을 늘리지 못한다, 역할을 빼면 다음 요청부터 줄어든다). 클라이언트 주체(`client_credentials`, 사용자 없음): 토큰 스코프 ∩ 그 클라이언트에 테넌트별로 배정한 서비스 역할(`ClientRoleAssignment(client, tenant, role)`)의 스코프 — 배정이 없으면 빈 집합. AI 주체: 규칙에 지정한 스코프 ∩ 규칙 `owner`의 **실행 시점** 스코프. 규칙 없는 제안(MCP·수동)을 실행하는 주체의 권한은 M5 「실행 권한」. |
| 객체 규칙 | `rule(scope, model)` 함수 `(principal, obj) -> bool` 과 같은 뜻의 쿼리 필터 `(principal, qs) -> qs`를 짝으로 등록(예: 담당자만 수정). 짝이 없으면 등록 오류. |
| 판단 | `check(principal, scope, obj=None)` → 허가 / `Denied(reason: tenant·scope·rule)`. `filter(principal, scope, qs)`. |
| 이벤트 | `perm.denied`(보안 기록, M4), `perm.role.changed` |
| 보호 규칙 | ① 위임 상한: 역할을 배정하거나 역할의 스코프를 고칠 때, 결과 스코프가 편집자 자신의 실효 스코프의 부분집합이어야 한다. ② 자기가 가진 역할의 스코프 편집 금지(자기 역할 배정·해제도 금지). ③ `tenant=null` 전역 역할·`system` 역할은 화면에서 수정 금지(복제만). ④ owner 역할은 owner만 배정·해제. ⑤ 마지막 owner 강등·삭제 금지 — 강등·삭제·멤버십 비활성은 같은 테넌트의 owner 배정 행 전체를 `SELECT … FOR UPDATE`로 잠근 뒤 남은 활성 owner 수를 세서 1 미만이면 거부(두 owner가 동시에 서로를 강등해도 하나는 실패). |

**Django**: `kit_perm`. `@require_scope("booking.update")` 뷰 데코레이터, ninja `auth=` 어댑터(DRF `KitPermission`은 DRF 고객이 생길 때), Django admin `has_*_permission` 믹스인. 확장 지점 — `@rule`, 역할 선언 `SANDCORP_KIT["PERM"]["ROLES"]`.
**Spring**: `kit-perm` — `@RequireScope`, Spring Security `PermissionEvaluator` 구현, JPA `Specification` 필터.
**시험 기준**: `spec/vectors/perm/` 스코프 일치 벡터 / 토큰 스코프가 역할보다 넓어도 교집합만 / 객체 규칙 함수와 쿼리 필터가 같은 결과(속성 시험) / 마지막 owner 보호(owner 둘이 동시에 서로 강등 → 정확히 하나만 성공) / admin이 자기 역할에 `*` 추가 거부, 자기보다 넓은 역할 배정 거부, 전역 역할 수정 거부 / 클라이언트 주체에 서비스 역할이 없으면 모든 검사 거부 / 거부마다 보안 기록 1건(업무 롤백과 무관하게 남음).
**범위 밖**: ABAC 정책 언어. 필드 단위 읽기는 M0 「필드 공개」(`read_scope`)가 맡고 privacy 마스킹은 추가 층.

### M2 인증

**목적**: 고객 서버 안에서 로그인·소셜·토큰·세션을 끝내고, 필요하면 그 서버가 MCP 클라이언트의 인가 서버가 된다.

**세 모드** (함께 켤 수 있다)

| 모드 | 쓰임 |
|---|---|
| `session` | 관리자 웹: 아이디/비밀번호 + 소셜, Django 세션 |
| `authorization_server` | 키트가 OAuth 2.1/OIDC 인가 서버. SPA·모바일·MCP 클라이언트(claude.ai)가 토큰을 받는다 |
| `resource_server` | 외부 IdP(고객 사내 IdP, 또는 샌드코프 사이트면 sandcorp-auth)의 토큰만 검증 |

| 규약 | 내용 |
|---|---|
| `ExternalIdentity` | `user`, `provider`(kakao·naver·google), `provider_sub`(카카오 회원번호, 네이버 `response.id`, 구글 `sub`), `email`, `email_verified`, `display_name`, `linked_at`. (provider, provider_sub) 유일. 자동 병합 없음. |
| 제공자 기능 | `ProviderCaps` 선언: google `oidc=True, pkce=True, nonce=True`(ID 토큰 RS256·`iss`·`aud`·`exp`·`nonce` 검증), kakao `oidc=False, pkce=True`(접근 토큰 → 사용자 API), naver `oidc=False, pkce=False`(state + 접근 토큰 → `/v1/nid/me`의 `response.id`). OIDC가 아닌 제공자는 nonce·ID 토큰 단계를 건너뛰고, 프로필 응답의 `resultcode`·필수 필드로 검증. |
| `FederatedSubject` | `resource_server` 모드: 외부 토큰의 `(iss, sub)` 쌍 → 내부 `user` 매핑, `(iss, sub)` 유일. issuer는 설정의 허용 목록만(`TRUSTED_ISSUERS: [{iss, jwks_uri, audience, tenant_claim}]`). 다른 issuer의 같은 `sub`는 다른 사람. 매핑이 없으면 `on_first_federated_login`(기본: 거부)로 정한다. 사람이 없는 외부 클라이언트 토큰(`sub`가 클라이언트)은 `FederatedClient(iss, client_id)` → 서비스 역할(M1 클라이언트 주체). |
| `OAuthClient` | `client_id`, `secret_hash`, `type`(confidential·public), `redirect_uris[]`, `allowed_scopes[]`, `metadata_url`(CIMD), `first_party`(동의 생략) |
| `AuthorizationCode`·`Consent`·`RefreshTokenFamily`·`SigningKey` | sandcorp-auth 원형. 키 회전 시 옛 키 JWKS에 유지. 서명: 액세스 토큰은 EdDSA(Ed25519) 기본, **ID 토큰은 RS256 필수**(OIDC Core 15.1 — OP 필수 구현) + EdDSA 선택. 클라이언트별 `id_token_signed_response_alg`(기본 RS256). 키는 알고리즘마다 활성 1개. |
| 토큰 | 액세스 JWT 10분(`iss`, `sub`, `aud`=요청한 `resource`의 정규 URI, `scope`, `client_id`, `tenant`, `jti`, `iat`, `exp`). ID 토큰(요청 스코프에 `openid`가 있을 때만, 토큰 엔드포인트에서만): `iss`, `sub`, `aud`=`client_id`, `exp`, `iat`, `auth_time`, `nonce`(요청에 있었으면 그대로), RS256이면 `at_hash`. 액세스 토큰을 ID 토큰으로, ID 토큰을 액세스 토큰으로 받지 않는다(`typ` `at+jwt` 구분). 리프레시 불투명 30일·회전·재사용 감지 시 패밀리 폐기. |
| `resource` 결속 | authorize와 token 요청 모두 `resource`(RFC 8707) 필수 — 둘이 다르면 `invalid_target`. 등록된 `Resource`만 허용. 발급 토큰의 `aud`는 그 하나. 자원 서버(MCP 포함)는 `aud`가 자기 정규 URI가 아니면 401 `invalid_token`. 받은 토큰을 다른 상류 API로 넘기지 않는다(token passthrough 금지). |
| 회수 | 즉시 회수(다음 요청부터): 동의 철회·멤버십 정지·사용자 비활성·클라이언트 정지 → 해당 리프레시 패밀리 폐기 + **grant 판 번호**: `GrantVersion(user, client, tenant, version)` — 액세스 토큰에 발급 시점 판을 `gv` 클레임으로 넣고, 회수는 `version += 1`. 발급과 회수는 같은 행을 `SELECT … FOR UPDATE`로 잠가 직렬화한다(발급이 판을 읽은 뒤 회수가 올리면 그 토큰은 낮은 판이 된다). 자원 서버는 `gv` ≠ 현재 판이면 거부(판은 오르기만 하므로 `<` 와 같다) — 시각 비교를 쓰지 않으므로 같은 시각(초 단위 `iat`) 발급·회수에도 빈틈이 없다. 같은 키트 안의 자원 서버는 이 표를 직접 보므로 유예 0. 외부 자원 서버는 액세스 토큰 수명(10분)이 최대 유예. 유출 키: `kit_keys revoke <kid>` → JWKS에서 즉시 빼고 그 kid로 서명한 토큰 전부 거부, 키트가 발급한 토큰은 `JwksCache` 를 거치지 않고 DB 의 서명 키를 바로 읽어 회수가 다음 요청부터 걸린다(유예 0, 바깥 issuer 만 `JwksCache`). 정상 회전은 옛 키 유지. |
| 비밀 저장 | 클라이언트 비밀: Django 비밀번호 해시. 인가 코드·리프레시 토큰·서명 링크 토큰·OTP·확인 코드: SHA-256(HMAC, 서버 비밀) 해시만 저장(sandcorp-auth `code_hash`·`token_hash` 방식). 서명 개인키: `KIT_KEY_ENCRYPTION_KEY`로 암호화해 저장(sandcorp-auth `private_key_encrypted` 방식), 메모리 밖으로 내보내는 API 없음. 로그·감사·오류 응답에 토큰·코드·비밀값을 남기지 않는다(M0 `secret` 필드 + 로그 필터 시험). |
| CIMD 조회 | `metadata_url`은 https만. 조회는 전용 fetcher: 리다이렉트 자동 추종 끔·각 단계마다 다시 검사(최대 3단계), 이름을 한 번 해석해 그 IP로 연결(DNS 재결속 방지), 사설·루프백·링크 로컬·CGNAT·IPv6 ULA/링크 로컬·IPv4 매핑 IPv6 거부(수동 문자열 검사 대신 `ipaddress` 객체 판정), 연결 3초·전체 5초, 본문 64KB 상한, `Content-Type: application/json`만, 문서의 `client_id`가 URL과 정확히 같아야 함, 캐시는 HTTP 캐시 헤더(최대 24시간). 이 fetcher를 코어 관문 M0.2 ③(`trust="user"`, `Limits.METADATA`)으로 뽑아낸다 — 소셜·JWKS 호출도 같은 관문. |
| 엔드포인트 | `/oauth/authorize`(PKCE S256 필수), `/oauth/token`, `/oauth/revoke`, `/oauth/userinfo`, `/oauth/jwks.json`, `/.well-known/openid-configuration`, `/.well-known/oauth-authorization-server`, 보호 자원마다 `/.well-known/oauth-protected-resource/<경로>` |
| 로그인 | 비밀번호(Django 해시) + 선택 TOTP, 로그인 실패 잠금(5회/15분), 소셜 state(전 제공자)·PKCE·nonce(제공자 기능에 따라)·600초(authkit `login` 이식) |
| 세션 경계 | 로그인 성공 시 세션 ID 재발급. 로그아웃은 POST만(CSRF 검사), 세션 삭제. 비밀번호 재설정: 메일 링크 토큰(해시 저장·30분·1회) → 바꾸면 그 사용자의 다른 세션 전부 끊고 리프레시 패밀리 폐기. 재설정 요청 응답은 계정 존재 여부와 무관하게 같음. 계정 연결·해제·비밀번호 변경·TOTP 끄기는 최근 인증(10분 이내) 필요, 아니면 재인증. 세션 쿠키 기반 쓰기 요청(POST·PUT·PATCH·DELETE)은 Django CSRF 필수, Bearer 요청은 CSRF 면제(쿠키를 읽지 않는다 — 한 요청에 세션과 Bearer가 함께 오면 400). 쿠키 `Secure`·`HttpOnly`·`SameSite=Lax`. |
| 이벤트 | `auth.login.succeeded`, `auth.login.failed`, `auth.identity.linked`, `auth.token.reuse_detected`, `auth.consent.granted`, `auth.consent.revoked`, `auth.key.revoked`, `auth.password.reset` |

**Django**: `kit_auth`. 설정 `SANDCORP_KIT["AUTH"] = {"MODES": [...], "ISSUER": "https://<고객 도메인>", "PROVIDERS": {"kakao": {"client_id": ..., "client_secret": ...}, ...}}`. 인가 서버는 authlib. 확장 지점 — `on_first_social_login(identity) -> user`(가입 정책), `extra_claims(user, client)`, `consent_template`. `manage.py kit_clients add|allow-scope`, `kit_keys rotate`.
**Spring**: `kit-auth` — Spring Authorization Server + Spring Security OAuth2 Client(카카오·네이버 등록 프리셋).
**시험 기준**: 가짜 제공자 셋으로 첫 로그인·연결·해제(마지막 신원 해제 거부) — 가짜 네이버는 ID 토큰 없이 프로필 API만 / 같은 `sub`, 다른 `iss` 두 토큰이 서로 다른 사용자로 매핑, 허용 목록 밖 issuer 거부 / PKCE 없는 요청·다른 redirect_uri·코드 재사용 거부 / `resource` 벡터: authorize와 token의 `resource`가 다르면 `invalid_target`, 자원 A용 토큰으로 자원 B(MCP) 호출 401 / ID 토큰: `openid` 없으면 미발급, RS256 서명·필수 클레임·nonce 그대로, 액세스 토큰을 ID 토큰 자리에 내면 거부 / 리프레시 재사용 → 패밀리 폐기, 같은 리프레시로 동시 요청 2건 → 하나만 성공하고 다른 하나는 재사용 감지 / 동의 철회·멤버십 정지 → 키트 내부 자원 서버에서 다음 요청 401, `FixedClock` 같은 시각에 발급 → 회수 → 그 토큰 거부, 발급·회수 동시 실행(PostgreSQL 3라운드×12스레드=36회, MySQL 1라운드×12회)에서 회수 뒤 살아남는 토큰 0 / 키 회전 뒤 옛 토큰 만료까지 검증, `revoke`한 kid 토큰은 즉시 거부, JWKS 조회 실패 중에는 캐시된 키로 계속 검증(authkit 규칙) / CIMD fetcher: 사설·IPv6 ULA·169.254 주소, 공개→사설로 리다이렉트, 64KB 초과, 5초 초과를 모두 거부 / 로그아웃 GET 거부, CSRF 없는 세션 POST 403, 비밀번호 재설정 뒤 다른 세션 끊김 / 로그·오류 응답에 토큰 문자열 없음 / claude.ai CIMD 클라이언트 고정본(claude.ai 공개 메타데이터 문서를 `spec/vectors/auth/cimd/claude-ai.json`으로 저장, fake fetcher가 제공)으로 authorize→token→MCP 호출 자동 시험 — 실제 claude.ai 커넥터 수동 시험은 공개 주소가 생긴 뒤 L05 / authkit 검증 벡터 통과.
**범위 밖**: 동적 클라이언트 등록(DCR), SAML, 패스키, 애플 로그인(확장 지점으로 제공자 추가는 가능), 본인인증(PASS).

### M3 MCP 래퍼

**목적**: 서비스 함수·모델을 MCP 도구로 내놓고, 스코프로 도구를 거르고, 모든 호출을 감사한다.

| 규약 | 내용 |
|---|---|
| 전송 | Streamable HTTP 한 엔드포인트(기본 `/mcp`), 규격 판 `2025-11-25`(지원 목록 `["2025-11-25", "2025-06-18", "2025-03-26"]`). POST 한 메시지 → JSON 한 답(SSE 응답 안 함). 요청: `initialize`·`ping`·`tools/list`·`tools/call`. 알림(`notifications/initialized` 등)·응답만 담긴 POST는 받아들이면 202 본문 없음. GET은 서버발 SSE를 내지 않으므로 405, DELETE도 405(세션 ID를 쓰지 않는다 — `Mcp-Session-Id` 미발급). JSON-RPC 배치는 판에 따라: `2025-03-26`(배치 수신 MUST — 그 판 규격 「Batching」)이면 배열의 요청마다 처리해 응답 배열(알림만이면 202), 그 뒤 판(배치가 빠진 2025-06-18·2025-11-25)이면 400. 판은 `MCP-Protocol-Version` 헤더(없으면 2025-03-26 간주)로 정하고, `initialize`는 배치에 넣을 수 없다(400), 본문 상한 1MB 초과 413. `Origin` 헤더가 있으면 허용 목록(설정)과 비교해 다르면 403. `MCP-Protocol-Version` 헤더가 없으면 `2025-03-26`으로 간주, 지원 목록 밖이면 400. `initialize`는 클라이언트가 낸 판을 지원하면 그대로, 아니면 지원하는 최신 판으로 답한다. 무상태 서버라 `initialized` 전 요청도 거부하지 않는다(규격상 클라이언트 의무). JSON-RPC 오류는 HTTP 200 + `error`, 도구 실패는 `result.isError`. 인증 실패는 401 + `WWW-Authenticate`(M2), `aud`가 이 서버가 아니면 401. sandcorp-flow `views.py`가 이미 이 동작(202·405·400·413)이라 그대로 옮긴다. |
| `Tool` | `name`, `description`, `args`(JSON Schema), `scope`, `confirm`(bool), `annotations`(readOnly·destructive·idempotent), `handler(ctx, args)` |
| 쓰기 경로 | 모든 쓰기 도구의 handler는 업무 서비스 함수(`services.<자원>.<동작>(principal, ...)`)를 부른다. 모델 `save()`를 직접 부르는 handler는 등록 오류. |
| `ToolContext` | `principal`, `tenant`, `clock`, `request_id` |
| 목록 거르기 | `tools/list`는 실효 스코프로 부를 수 있는 도구만. `tools/call`도 다시 검사. |
| 2단계 확인 | `confirm=True` 도구는 첫 호출에서 미리보기 + `confirm_token`(도구·테넌트·`user_id`·인자 해시에 묶인 HMAC, 300초, 1회). 같은 인자로 토큰을 실어 다시 부르면 실행. 이것은 **재확인**(모델이 미리보기를 사용자에게 보이도록 유도)일 뿐 사람 승인 증거가 아니다 — 같은 클라이언트가 즉시 다시 부를 수 있다(flow `confirm.py` 주석과 같은 한계). 낮은 위험(되돌릴 수 있는 수정)에만 쓴다. |
| 사람 승인 필요 도구 | `approval="human"` 도구(삭제·발송·결제·환불·역할 변경 기본값)는 MCP에서 직접 실행하지 않는다. 호출하면 M5 `Proposal`(요청자 = 그 사용자, 경로 `mcp`)을 만들고 `{"status": "pending_approval", "proposal_id"}`를 돌려준다. 승인은 MCP·API 토큰으로는 못 하고 키트 웹 세션(최근 인증 10분 이내)에서 요청자가 아닌 사람만 한다. 실행은 승인 기록이 있을 때 M5가 한다. |
| 모델 도구 묶음 | `ModelToolset(model, list_spec, scopes={"read": ..., "write": ...}, write_fields=[...], service=<서비스 모듈>, actions=[...])` → `list_<복수>`, `get_<단수>`, `create_`, `update_` 자동 생성 — 읽기 필드·공개 규칙은 `list_spec` 이 정한다(따로 `fields` 를 받지 않는다). 삭제는 자동으로 만들지 않고 `actions` 로 명시한다. `create_`·`update_`는 `write_fields`(필드별 허용 목록, 기본 빈 목록 → 쓰기 도구 안 만듦)만 받고 `service.create/update`를 거친다 — 상태·금액·FK 같은 필드는 허용 목록에 넣지 않고 전용 `actions`(서비스 함수의 상태 전이)로만. 서비스가 없으면 쓰기 도구를 만들지 않는다. 출력은 M0 「필드 공개」. 목록은 M0 목록 규약, 쪽 넘김은 M0의 keyset `cursor`. |
| 감사 | 호출마다 `audit` 1건: 도구·인자(`secret` 제거, privacy 마스킹)·결과(ok·tool_error·denied·confirm_issued·proposal_created)·소요 ms. 출처 `mcp`. 거부(denied)는 M4 보안 기록. |
| 자기 승인 금지 | 승인 판정은 M5 규칙(`user_id` 기준). MCP에는 승인 도구가 없다. |

**Django**: `kit_mcp`. `@tool(name=..., scope=..., args=PydanticModel, confirm=False, approval=None)`, `kit_mcp.urls`. 프로토콜은 도구 handler 를 트랜잭션으로 감싸지 않는다 — 원자성은 업무 서비스 함수가 맡는다(바깥 롤백이 같은 연결의 보안 기록까지 지우지 않게). 확장 지점 — 도구 등록, 결과 직렬화기, 서버 이름·설명. `manage.py kit_mcp_tools`(도구·스코프 표 출력, 인가 서버 스코프 등록과 맞춰 본다).
**Spring**: `kit-mcp` — Spring AI MCP Server 위에 스코프 필터·확인·감사 인터셉터, `@KitTool` 애너테이션.
**시험 기준**: 스코프 없는 도구가 목록에 안 보이고 직접 불러도 `insufficient_scope` / confirm 토큰: 인자 하나 바꾸면 거부, 재사용 거부, 301초 뒤 거부 / 테넌트 B 객체 id로 `get_`하면 `not_found` / `update_booking`으로 `status`·`amount`·`course_id` 보내면 `invalid_args`(허용 목록 밖) / `approval="human"` 도구 호출 → 실행 0, `Proposal` 1건, 같은 토큰으로 승인 시도 불가 / 감사에 인자 비밀값 없음 / MCP 적합성 벡터 `spec/vectors/mcp/2025-11-25/*.json`: (입력 HTTP 요청 → 기대 상태·본문) — initialize 판 협상(지원 판 그대로·미지원 판은 `2025-11-25`), `notifications/initialized` POST → 202 빈 본문, GET → 405, 배치: 헤더 2025-11-25·2025-06-18이면 400, 헤더 2025-03-26 또는 헤더 없음이면 요청 2개 배치 → 응답 배열 2개·알림만 배치 → 202·`initialize` 포함 배치 → 400, 헤더 `MCP-Protocol-Version: 1999-01-01` → 400, 헤더 없음 → 2025-03-26 처리, 허용 밖 `Origin` → 403, 다른 `aud` 토큰 → 401, cursor 위조 → `invalid_cursor`.
**범위 밖**: resources·prompts·sampling, stdio 전송, MCP 클라이언트 쪽(외부 MCP 서버 호출은 M5 연결의 확장 지점).

### M4 감사 로그·변경 이력

**목적**: 누가·무엇을·언제·어디서(웹·API·MCP·AI·작업·가져오기) 바꿨는지 한 표에 남기고, 객체마다 이력 타임라인을 준다.

| 규약 | 내용 |
|---|---|
| `AuditEvent` | `id`(ULID), `tenant`, `at`, `actor_sub`, `actor_kind`, `actor_display`, `via`, `action`(`<자원>.<동작>`), `target_type`, `target_id`, `changes`(`{필드: [이전,이후]}`), `meta`(JSON), `request_id`, `ip`(privacy 정책으로 마스킹), `result`(ok·denied·error) |
| 성질 | 추가만(수정·삭제 API 없음). 보관 기간 정리는 정책으로만. 행마다 앞 행 해시를 잇는 선택 기능(`HASH_CHAIN`) — 전자서명 증적에 쓴다. |
| 추적 | `track(model, fields=[...], exclude=[...], label=...)` 선언 → 저장·삭제 때 diff 자동 기록. 기본 거부: `fields`로 선언한 열만 남기고, `fields`가 없으면 시작 오류, `exclude`는 선언한 필드 안에서만. 대량 `update()`는 서비스 함수가 명시 기록. |
| 조회 | `history(obj)` → 타임라인 항목 `{at, actor, via, action, changes, ai_draft}`. HTTP `GET /kit/audit/<type>/<id>/`. 목록 규약으로 전체 검색. |
| 두 저장 경로 | ① 업무 변경 감사(`result=ok`, diff): 업무와 **같은 트랜잭션** — 롤백되면 같이 없다. ② 보안 기록 `SecurityEvent`(권한 거부·인증 실패·확인 토큰 거부·`tenant_mismatch`·원문 열람 거부): 업무 트랜잭션과 **별도 DB 연결(autocommit)**로 즉시 쓴다 — 업무가 롤백돼도 남는다. 같은 요청 안의 같은 거부(`request_id`·`action`·`reason`)는 1건으로 합친다. 같은 표 구조, `kind` 열로 구분. |
| 이벤트 | 없음(감사가 이벤트의 끝) |

**Django**: `kit_audit`. 요청 미들웨어가 `request_id`·IP·주체를 문맥에 넣는다. Django admin `LogEntry`와 별개. 확장 지점 — 필드 표시 이름·값 포맷터, 보관 기간.
**Spring**: `kit-audit` — Hibernate `PostUpdateEventListener` + 같은 표.
**시험 기준**: 같은 트랜잭션 롤백 시 업무 감사도 없음, 같은 트랜잭션 안에서 난 권한 거부는 롤백 뒤에도 보안 기록 1건 / diff에 바뀐 필드만 / 암호화 필드는 `["***","***"]` / MCP·AI·가져오기 출처가 각각 기록 / 해시 사슬 끊김 감지 명령.
**범위 밖**: 외부 SIEM 전송(Outbox 토픽으로 확장 가능), 시점 복원(되돌리기).

### M5 AI 실행·승인 큐

**목적**: LLM 호출을 한 곳으로 모아 모델 교체·비용·프롬프트 판을 관리하고, 「AI 초안 → 사람 승인 → 실행」 흐름과 자동화 규칙을 돌린다.

**실행**

| 규약 | 내용 |
|---|---|
| `LlmProvider` | `complete(LlmRequest) -> LlmResponse`. 요청: `model`, `system`, `messages`, `tools`, `max_tokens`, `temperature`, `response_schema`(JSON 출력). 응답: `text`, `json`, `tool_calls`, `usage(in, out, cached)`, `model`, `latency_ms`. 어댑터 anthropic·openai·fake(HTTP만, SDK 없음). HTTP는 M0.2 ③ 관문(`trust="operator"`, `Limits.LLM`). |
| 용도 경로 | `ROUTES = {"summary": "anthropic:claude-…", "classify": ...}` — 코드는 용도 이름만 부르고 모델은 설정에서 바꾼다. 실패 시 대체 모델 목록. |
| `PromptVersion` | `key`, `version`, `system`, `template`(변수 `{{ }}`), `params`, `output_schema`, `active`, `created_by`. 판은 바꾸지 않고 새로 더한다. 실행이 판을 기록한다. |
| `AiRun` | `id`, `tenant`, `purpose`, `prompt_version`, `provider`, `model`, `input_ref`(대상), `input_digest`, `output`, `usage`, `cost_krw`, `latency_ms`, `status`(ok·error·refused·budget_exceeded), `principal` 상태는 M0.2 ② 전이표. |
| 비용 | 모델별 단가 표(설정, 원화 환산율 포함) × usage. 한도는 테넌트별 월(`Asia/Seoul` 달력 월, 설정으로 바꿈). 호출 전 **예약**: 최대 비용 = 입력 토큰 추정 × 입력 단가 + `max_tokens` × 출력 단가를 `AiBudget(tenant, month)` 행을 `SELECT … FOR UPDATE`로 잠그고 `reserved`에 더한다 — `spent + reserved + 이번 최대 > 한도`면 `budget_exceeded`로 호출 안 함. 끝나면 실제 usage로 정산(`reserved` 빼고 `spent` 더함). 실패해도 제공자가 과금한 usage가 있으면 그만큼 정산, 응답 없이 끊기면 최대 비용으로 정산. 대체 모델로 넘어가면 새로 예약. 월 경계를 넘긴 호출은 예약한 달에 정산. 15분 넘게 정산 안 된 예약은 워커가 최대 비용으로 확정. |
| 개인정보 | 보내기 전 privacy 마스킹 훅(용도별 켜기). 입력 원문 저장은 설정(기본 해시만). |

**승인 큐·자동화**

| 규약 | 내용 |
|---|---|
| `Action` | 코드로 등록하는 실행 단위: `key`, `scope`, `preview(payload) -> 표시용`, `execute(principal, payload) -> 결과`. 예: `notify.send`, `booking.update_status`. |
| `Proposal` | `id`, `tenant`, `action_key`, `target`, `target_version`(만들 때 대상의 판 번호·`updated_at`), `payload`, `draft_text`(AI가 쓴 문장), `reason`(AI 판단 근거 3줄 이내), `ai_run`(null 가능), `rule`(null 가능 — K18에서는 항상 null, K19가 FK를 더한다), `origin`(rule·mcp·manual), `requested_by_user`(사람 요청자 `user_id`, 규칙발이면 null), `requested_via`(web·api·mcp), `requested_scopes`(요청 당시 위임 상한), `rule_owner_user`(규칙발이면 규칙 owner), `decision_kind`(human·auto), `executor_principal`(AI·system 주체 표시), `status`(pending·approved·rejected·executing·executed·failed·expired), `version`(낙관적 잠금), `decided_by_user`, `decided_at`, `decision_note`, `edited`(사람이 고쳤나), `expires_at`, `execution_key`(멱등 키 = `proposal.id`) |
| `Rule` | `name`, `trigger`(이벤트 이름 또는 주기), `condition`(필드 비교 목록, 코드 없음), `purpose`(프롬프트 키), `action_key`, `mode`(auto·approve), `scopes`(AI 주체에 줄 스코프), `enabled`, `owner`, 집계 `runs_7d`·`auto_7d`·`pending`·`failed_7d` |
| 흐름 | 트리거 → 조건 → AiRun → `Proposal` → mode가 auto면 바로 execute, approve면 대기 → 사람이 승인(초안 수정 가능)/반려 → execute → 결과 기록. 실행 주체는 AI 주체, 승인자는 감사에 함께. `approval="human"` 액션은 규칙 mode가 auto여도 approve로 취급. |
| auto 경로 | 자동 실행 자격: `origin=rule` + 규칙 `mode=auto` + 액션이 `approval="human"` 아님 — 셋 다일 때만. mcp·manual 제안과 `approval="human"` 액션은 언제나 `pending`으로 가고 사람 승인 없이는 실행되지 않는다. 자격이 있으면 제안을 `status=approved`, `decision_kind=auto`, `decided_by_user=null`로 만들고 사람 승인과 같은 `approved → executing` 조건부 전이를 탄다. 실행 직전 검사에서 승인자 검사 자리는 「자동 자격 재확인」이 대신한다: 규칙이 여전히 `enabled`·`mode=auto`이고 액션이 `approval="human"`이 아닐 것(아니면 `failed: auto_revoked` — 승인으로 넘기지 않고 다시 제안). 근원(규칙 owner) 검사·객체 규칙·`target_version` 검사는 사람 승인 경로와 같다. `decision_kind`(human·auto)는 `Proposal` 필드, 감사에 승인자 대신 `auto(rule=<id>)`. |
| 실행 권한 | 승인 큐는 권한을 늘리지 못한다 — 실행은 「권한의 근원」과 승인자 **둘 다** 그 동작을 그 대상에 할 수 있을 때만. 근원(origin별): `rule` → 규칙 owner(실효 스코프 = 규칙 스코프 ∩ owner 실행 시점 스코프), `mcp`·`manual` → 요청자(실효 스코프 = 요청 당시 위임 상한(토큰 스코프 ∩ 역할, `Proposal.requested_scopes`에 저장) ∩ 요청자의 실행 시점 역할 스코프). 실행 주체 `executor_principal`(kind=ai 또는 system)의 `scopes`는 이 근원 실효 스코프로 만들고, 객체 규칙은 근원 사용자의 신원으로 판정한다(예: 담당 강사 규칙은 요청자가 담당인지). 실행 직전 `check(근원, action.scope, target)`와 `check(승인자, action.scope, target)`(auto 경로는 승인자 검사 대신 「자동 자격 재확인」)가 모두 허가여야 한다 — 하나라도 거부면 `failed: forbidden`(보안 기록). 근원 사용자가 비활성·멤버십 정지면 실행 안 함. |
| 상태 전이 | 조건부 갱신만: `UPDATE … SET status='approved', version=version+1 WHERE id=? AND status='pending' AND version=? AND expires_at > now` — 영향 행 0이면 409 `proposal_conflict`(동시 승인·승인과 반려 경합에서 하나만 이김). 실행: `approved → executing`도 조건부. 실행 직전 다시 검사: 만료, 승인자의 현재 스코프(승인 뒤 권한 회수 시 `failed: approver_revoked`), 규칙 owner의 현재 스코프, 대상의 `target_version`이 그대로인지(다르면 `failed: target_changed` — 다시 제안). `execute`는 `execution_key`를 받아 같은 키 재실행 시 앞 결과를 돌려준다(액션 구현 의무, 외부 효과는 M0 「외부 효과」). `executing`에서 죽으면 워커가 임대 만료 뒤 같은 키로 다시 부른다. 전이표·실행 임대는 M0.2 ②. |
| 「AI 초안」 표시 | AI가 쓴 텍스트를 저장하는 필드는 `AiAuthored` 메타(작성 run, 사람이 고쳤나)를 같이 남긴다 → UI 배지. 감사 타임라인 `ai_draft: true`. |
| 금지 | 자기 승인 금지: 결정자 `user_id`가 `requested_by_user` 또는 `rule_owner_user`와 같으면 거부(`self_approval`) — 세션·OAuth·MCP 어느 경로로 바꿔 와도 `user_id`로 비교. 결정은 웹 세션에서만(Bearer 토큰 결정 거부). 만료된 제안 실행 금지. 규칙 스코프가 owner보다 넓으면 저장 거부. |
| 이벤트 | `ai.run.completed`, `ai.proposal.created`, `ai.proposal.decided`, `ai.proposal.executed`, `ai.rule.toggled` |
| HTTP | `GET /kit/ai/proposals?filter[status]=pending`, `POST …/{id}/approve {draft_text?}`, `POST …/{id}/reject {note}`, `GET /kit/ai/rules`, `PATCH /kit/ai/rules/{id} {enabled}`, `GET /kit/ai/runs`, `GET /kit/ai/connections`(MCP 연결·외부 어댑터 상태와 권한 범위) |

**Django**: `kit_ai`. 확장 지점 — `@action`, 제공자 어댑터, 조건 연산자, 대시보드 요약 용도(`summary.daily`)·분류(`classify.<자원>`)·다음 행동(`next_action.<자원>`) 기본 프롬프트.
**Spring**: `kit-ai` — Spring AI `ChatClient`를 제공자 어댑터로 감싸고 같은 표.
**시험 기준**: fake 제공자로 규칙 하나가 이벤트→제안→승인→실행→감사까지 / 판 바꾸기 뒤 새 실행만 새 판 / 한도 초과 시 호출 0, 한도 직전에서 동시 호출 10건 → 예약 합이 한도를 넘는 호출은 0 / 자기 승인 거부(같은 사람이 세션으로 요청하고 다른 클라이언트 토큰으로 결정해도 거부, 규칙 owner의 승인 거부) / 동시 승인 2건 → 하나만 성공·실행 1회, 승인과 반려 동시 → 하나만 / auto 경로 — auto 규칙 제안은 사람 결정 없이 실행 1회·감사 `auto(rule=…)`, 실행 직전 규칙을 끄거나 approve로 바꾸면 `failed: auto_revoked`·외부 효과 0 / 사람 승인 강제(따로) — auto 규칙이 `approval="human"` 액션을 내면 `pending`·실행 0, 다른 직원 승인 뒤에만 실행, mcp·manual 제안은 auto 자격 없음 / 권한 확대 시험 — `booking.read`만 위임된 MCP 토큰은 쓰기 도구가 `tools/list`에 없고 `tools/call`은 입구에서 거부(제안 0), 필요한 스코프로 위임된 토큰으로 제안을 만든 뒤 요청자 역할에서 그 스코프를 회수 → owner가 승인해도 `failed: forbidden`, 담당이 아닌 강사가 요청한 제안을 owner가 승인 → 객체 규칙 거부, 요청자 역할 회수 뒤 실행 → 거부 / 승인 뒤 승인자 역할 회수 → 실행 `failed: approver_revoked` / 대상이 바뀐 뒤 실행 → `target_changed` / `executing` 중 워커 죽임 → 재실행해도 외부 효과 1회 / 승인 때 고친 초안이 실행 payload에 반영되고 `edited=true` / 제공자 오류 시 대체 모델로 1회.
**범위 밖**: 에이전트 루프(여러 번 도구 호출하며 스스로 계획), 임베딩·RAG, 미세 조정, 스트리밍 UI.

### M6 알림 발송

**목적**: 알림톡·SMS·메일을 템플릿·예약·재시도·대체 발송으로 보낸다.

| 규약 | 내용 |
|---|---|
| `Channel` | `send(Message) -> SendResult(provider_id, accepted)`, `status(provider_id)`, `lookup(idempotency_key)`. 어댑터: `smtp`(메일), `solapi`(SMS·LMS·알림톡), `fake`. 다른 대행사는 확장 지점. |
| `Template` | `key`, `channel`(alimtalk·sms·lms·email), `subject`, `body`(변수 `#{이름}` — 알림톡 문법에 맞춤), `kakao_template_code`, `kakao_status`(승인 대기·승인·반려), `buttons`, `purpose`(info·ad), `fallback_template`(알림톡의 SMS/LMS 대체 문구, 선택) |
| `Message` | `id`, `tenant`, `recipient`(전화·메일), `channel`, `template`, `vars`, `due_at`, `status`(queued·sending·accepted·delivered·failed·cancelled·unknown), `attempts`, `provider_id`, `idempotency_key`, `fallback_of`(대체 발송이면 원 메시지), `error`, `related`(대상 객체). `accepted`=대행사 접수, `delivered`=최종 전달(결과 웹훅 또는 `status` 조회) — 둘을 구분해 기록. 상태는 M0.2 ② 전이표, 전화 `recipient`는 M0.2 ⑥ `PhoneNumber`(`e164` 저장·수신 거부 대조). |
| 채널별 정책 | 알림톡: `purpose=info`만, `kakao_status=승인`인 템플릿만 발송(광고성 내용이 일부라도 있으면 발송 불가 — 카카오 심사 가이드). `purpose=ad` 알림톡 템플릿은 저장 거부. 광고성(`ad`)은 SMS·LMS·메일만: 수신 동의 확인·밤 21시~8시 차단·「(광고)」 머리말·수신 거부 방법 문구. 수신 거부 목록은 모든 채널. 같은 (템플릿·수신자·대상) 중복 발송 막기(멱등 키). |
| 대체 발송 | 책임은 **키트 한 곳**. 솔라피 알림톡은 `kakaoOptions.disableSms=true`로 대행사 자체 대체 발송을 끄고, 알림톡 실패가 최종 확인되면 키트가 `fallback_template`으로 SMS/LMS `Message`를 새로 만든다(1회, `fallback_of` 연결). 대체 문구가 없으면 대체하지 않는다. SMS·LMS는 등록된 발신번호(`NOTIFY.SENDER`)가 없으면 설정 점검 실패. 길이는 솔라피 기준대로 **EUC-KR 바이트**(한글 2바이트, 영문·숫자·공백·줄바꿈 1바이트)로 세어 90바이트 넘으면 LMS로(키트가 정하고 대행사 자동 판별에 맡기지 않는다), LMS 2,000바이트 초과는 발송 전 거부. EUC-KR로 표현할 수 없는 문자(이모지·일부 한자·확장 한글)가 있는 SMS/LMS는 발송 전 `unencodable_char`(문자 위치 포함)로 거부 — 대행사의 처리가 문서에 없으므로 몰래 바꾸지 않는다. 알림톡 본문은 이 제한 밖(대체 문구에만 적용). |
| 예약·재시도 | 코어 Outbox(`due_at`) — 대행사 예약 발송 기능은 쓰지 않는다(키트가 시각에 보낸다). 그래서 취소·변경은 `queued` 동안 `cancel(message)`·`reschedule(message, due_at)`로 Outbox 행을 고치고, `sending` 이후에는 거부. 일시 오류만 재시도, 번호 오류는 즉시 failed. 재시도 전에 `lookup`으로 접수 여부 재조회(M0 「외부 효과」). |
| 결과 웹훅 | 신뢰 경계: 웹훅 본문은 「다시 조회하라」는 신호일 뿐, 상태·대체 발송은 대행사 조회 API(`status(provider_id)`) 결과로만 정한다(M9 PG 웹훅과 같은 원칙). ① 서명: 솔라피는 등록 때 `secret`을 넣어 `X-Solapi-Signature: t=<유닉스 초>,v1=<hex>`를 받는다 — `HMAC-SHA256(key=hex(SHA1(secret)), msg="<t>.<원본 본문 바이트>")`를 상수 시간 비교, 파싱 전 원본 바이트로 검사. 서명 없는 요청과 옛 `X-Solapi-Secret`만 온 요청은 401. ② 시각: 문서대로 `|now−t| ≤ 300초`를 넘으면 401(재전송 때 `t`가 새로 붙는지 문서에 없어 거부해도 손실 없음 — 아래 정기 조회가 상태를 맞춘다). ③ 결속: URL `/kit/notify/webhooks/solapi/<endpoint_id>/`가 테넌트·대행사 계정·비밀을 정하고, 본문의 `messageId`가 그 테넌트의 `Message.provider_id`와 맞을 때만 재조회 대상 — 모르는 id는 무시·보안 기록. ④ 중복: 본문은 배열(여러 이벤트) — (`endpoint_id`, `messageId`, 이벤트 이름) 단위로 재조회를 한 번만 예약, 상태는 앞으로만 간다(`delivered`·`failed` 뒤 되돌림 없음), 대체 발송은 `fallback_of` 유일 제약으로 1회. ⑤ 누락 복구는 jobs 없이 코어 Outbox로: `accepted`를 기록하는 같은 트랜잭션에 상태 조회 Outbox 행(`due_at`=+10분)을 넣고, 조회 결과가 최종(`delivered`·`failed`)이 아니면 다음 조회 행을 간격을 늘려(10분·30분·2시간·6시간·24시간) 다시 넣는다 — 24시간 뒤에도 미확정이면 `unknown`·운영 알림. 웹훅이 먼저 와서 최종 상태가 되면 남은 조회 행은 할 일 없이 끝난다. 그래서 notify는 jobs에 의존하지 않고 K14(K13 Outbox 위)에서 완결된다. 비밀은 `EncryptedField`(M13, 없으면 설정값) — 키트가 웹훅 등록 때 무작위 생성. 재조회 HTTP는 M0.2 ③ 관문. |
| 이벤트 | `notify.message.sent`, `notify.message.failed`, `notify.message.delivered`(대행사 결과 웹훅 → 조회로 확인) |

**Django**: `kit_notify`. `notify.send(template_key, to=..., vars=..., due_at=..., related=obj)`. 확장 지점 — 채널 어댑터, 수신자 해석(`recipient_for(user)`), 결과 웹훅 URL `/kit/notify/webhooks/<provider>/`.
**Spring**: `kit-notify` — `NotificationSender` 빈 + 같은 대기열.
**시험 기준**: fake 채널로 예약 발송이 `due_at` 전에는 안 나감 / 예약 취소·시각 변경(queued) 성공, sending 이후 거부 / 알림톡 실패 → 키트가 SMS 대체 1회, 솔라피 어댑터가 만든 요청 본문에 `disableSms: true`(HTTP 가짜 서버로 본문 검사 — 응답 고정본은 솔라피 공식 문서 예시로 만들고 실계정 녹화는 L02에서 교체) / `purpose=ad` 알림톡 템플릿 저장 거부 / 광고성 밤 발송 차단 / 길이 벡터 `spec/vectors/notify/sms-length.json`: 한글 45자(90B) → SMS, 한글 46자(92B) → LMS, 영문 90자 → SMS·91자 → LMS, 한글 44자+영문 2자(90B) → SMS, 이모지 1개 포함 → `unencodable_char`, 2,001바이트 → 거부 / 발신번호 미등록 시 `kit_check` 실패 / 접수(accepted)와 전달(delivered)이 따로 기록 / 멱등 키 중복 0 / 템플릿 변수 누락 시 발송 전 오류 / 결과 웹훅 벡터 `spec/vectors/notify/solapi-webhook.json`(문서 예시 본문·비밀·`t`로 만든 서명): 맞는 서명 → 재조회 예약, 본문 1바이트 바꿈·서명 없음·`X-Solapi-Secret`만·301초 지난 `t` → 401, **위조한 알림톡 실패 통보(서명 틀림, 또는 서명은 맞지만 조회 결과가 delivered) → 대체 SMS 0건**, 다른 테넌트의 `messageId` → 무시·보안 기록·발송 0, 같은 실패 통보 2번(재전송) → 대체 1건 / 웹훅이 오지 않음 → FixedClock으로 시각을 넘기면 Outbox 상태 조회로 `delivered`(jobs 모듈 미설치 상태에서), 24시간 미확정 → `unknown`·운영 알림.
**범위 밖**: 앱 푸시(FCM), 친구톡, 대량 마케팅 캠페인 관리, 수신 통계 대시보드.

### M7 엑셀 가져오기·내보내기

**목적**: 열 정의 하나로 내보내기와 「올리기 → 미리보기 → 줄 단위 오류 → 확정」 가져오기를 한다.

| 규약 | 내용 |
|---|---|
| `SheetSpec` | `columns[]`: `header`(한글 제목), `field`, `type`(text·int·decimal·date·datetime·bool·choice·phone·email·money), `required`, `choices`(표시값↔저장값), `parse`/`format` 훅, `example`. `key_fields`(갱신 기준), `mode`(create·upsert). `phone` 칸은 M0.2 ⑥ `PhoneNumber.parse`(여러 번호 거부). |
| 내보내기 | 목록 규약(M0)의 쿼리 그대로 → xlsx 스트리밍(또는 CSV UTF-8 BOM/CP949). 첫 줄 제목, 형식 지정 셀(날짜·금액). 10만 줄 넘으면 jobs 작업으로 돌려 storage 서명 주소(jobs·storage 둘 중 하나라도 없으면 501 `feature_unavailable`). 출력 필드는 M0 「필드 공개」, privacy가 있으면 마스킹 추가. |
| 수식 방지 | 사용자 값 문자열은 xlsx에 항상 문자열 셀(`data_type='s'`)로 쓰고 수식 셀을 만들지 않는다. CSV는 `=`·`+`·`-`·`@`·탭·CR로 시작하는 값 앞에 `'`를 붙인다(숫자형 열의 음수는 숫자로 쓰므로 해당 없음). 오류 파일도 같은 규칙. 가져오기 때 수식 셀은 계산하지 않고 `invalid_type`. |
| 자원 제한 | 올리기 파일 10MB, xlsx 압축 해제 합계 100MB·항목 수 1만(zip 폭탄), 시트 1개, 행 5만·열 100(spec별 덮어쓰기). 넘으면 파싱 전에 거부(`file_too_large`·`too_many_rows`). 파싱은 openpyxl `read_only=True`. |
| 양식 | `GET …/template.xlsx` — 제목 줄 + 예시 줄 + 선택지 드롭다운(데이터 유효성). |
| `ImportJob` | `id`, `tenant`, `spec_key`, `file`, `status`(uploaded·validated·committing·committed·failed·expired — `committing`은 확정 트랜잭션 진행 중, 임대 만료 시 `validated`로 되돌림), `total`, `valid`, `invalid`, `errors[]`, `created_by`, `committed_at` 전이표·확정 임대는 M0.2 ②. |
| 오류 | 줄마다 `{row, column, code, message, value}`. 코드: `required`, `invalid_type`, `invalid_choice`, `duplicate_in_file`, `not_found`(참조), `exists`(create 모드), `forbidden`(객체 권한). |
| 확정 | `all_or_nothing`(기본) 또는 `valid_only`. 한 트랜잭션 안에서 **전부 다시 검증**한다(미리보기 뒤 바뀐 데이터·권한·참조 반영 — 미리보기와 결과가 다르면 `valid`/`invalid` 수를 다시 내고 all_or_nothing이면 확정 거부 `revalidation_failed`). 확정 시 `ImportJob` 행을 `FOR UPDATE`로 잠가 같은 작업 동시 확정을 막고(`uploaded/validated → committing` 조건부 전이), upsert는 `(tenant, key_fields)` 유일 제약 + `select_for_update`로 동시 가져오기 경합 시 한쪽이 `exists`/재시도. 줄 저장은 `SheetSpec.save_row` = 업무 서비스 함수(기본 제공 없음 — 모델 직접 저장 기본값을 두지 않는다). 줄마다 감사(`via=import`, `meta.import_job`). 같은 (테넌트, 파일 해시) 재확정 금지(유일 제약). |
| 오류 파일 | 원본에 「오류」 열을 더한 xlsx 내려받기 — 고쳐서 다시 올린다. 올린 사람과 `sheets.import` 스코프 보유자만, 서명 주소 300초, 원본·오류 파일은 7일 뒤 삭제(설정). |
| 이벤트 | `sheets.import.committed` |

**Django**: `kit_sheets`. 확장 지점 — `SheetSpec` 등록, 열 타입 추가, 줄 저장 함수(`save_row`, 필수 — 업무 서비스 함수).
**Spring**: `kit-sheets` — Apache POI SXSSF + 같은 오류 규약.
**시험 기준**: `spec/vectors/sheets/` 파싱 벡터(전화 `01000001234`→`010-0000-1234`, 날짜 엑셀 일련번호, 금액 `1,000원`) / 오류 좌표 벡터: 입력 파일(`spec/vectors/sheets/import/*.xlsx`)마다 기대 오류 목록 `[{row, column, code}]`과 **정확히 같은 집합**(행 번호는 엑셀 표시 행, 제목 줄=1, 열은 제목 문자열) / all_or_nothing 중 하나 실패면 0줄 / 미리보기 뒤 참조 대상 삭제 → 확정 시 `revalidation_failed` / 같은 작업 동시 확정 2건 → 1건만 / 수식 벡터: `=1+1`·`@SUM(A1)`·`+cmd` 값이 내보낸 xlsx에서 문자열 셀, CSV에서 `'` 접두 / 11MB·zip 폭탄·5만1줄 거부 / 내보낸 파일을 그대로 가져오면 변경 0 / 다른 테넌트 참조 `not_found` / 오류 파일을 다른 직원(스코프 없음)이 받으면 403.
**범위 밖**: 서식이 자유로운 엑셀(병합 셀 양식) 해석, 수식 계산, 구글 시트 실시간 동기화.

### M8 관리자 UI 키트

**목적**: 시안 다섯 타입을 토큰으로 갈아 끼우고, 표·폼·필터·이력·자동화 화면을 키트 HTTP 규약에 바로 붙인다.

| 규약 | 내용 |
|---|---|
| 기술 | React 19 + TypeScript + Tailwind 3.4(시안과 같음). Next.js App Router에서 쓰되 Next 의존 없이(라우터는 주입). 글꼴 Pretendard. 차트는 인라인 SVG. |
| 토큰 | `@sandcorp-kit/ui/themes/<t1-classic…t5-mobile>`: Tailwind 프리셋 + CSS 변수(`--kit-bg`, `--kit-surface`, `--kit-fg`, `--kit-accent`, `--kit-accent-2`, `--kit-radius`, `--kit-row-h`, `--kit-font-size`, `--kit-shadow`). 값은 BRIEF 표 그대로. |
| 뼈대 | `AppShell variant=sidebar(t1)·topnav(t2)·iconbar(t3)·tree-tabs(t4)·bottom-tabs(t5)`. 메뉴는 데이터(권한 스코프로 숨김). t4 단축키 표시, t5 390px 터치 크기. |
| 표 | `DataTable`(서버 목록 규약, 정렬·선택·상태 배지·열 숨김·줄 높이 토큰·빈 상태·쪽 넘김), `BulkBar`(선택 건 일괄 동작) |
| 필터 | `FilterBar`(검색·칩·기간·자연어 검색 칸 — AI `classify`/`search` 용도에 연결), `ExportButton`(같은 쿼리로 M7) |
| 폼 | `Form`(zod 스키마, 필수 표시, 서버 `fields` 오류를 칸에), `Field` 종류 text·number·money·date·select·phone·file(M11) |
| 상세 | `Timeline`(M4 이력, AI 초안 배지), `NextActionBox`(AI 다음 행동 → 제안 만들기) |
| 대시보드 | `StatTile`, `TrendChart`, `TaskList`, `AiSummaryCard` |
| 자동화 | `ConnectionList`(연결·상태·권한 범위), `RuleCard`(트리거→판단→행동, 켜기/끄기, 실행 수), `RunLog`(자동·승인 대기·실패 탭, 승인·반려·초안 고치기), `AiBadge` |
| 가져오기 | `ImportWizard`(올리기 → 미리보기 표 + 줄 오류 → 확정 → 결과) |
| API 묶음 | `createKitClient(baseUrl, auth)` — `spec/openapi`에서 만든 타입. 화면은 이 클라이언트만 쓴다. |
| 문구 | 컴포넌트에 자기 설명 문구 없음. 빈 상태·오류·되돌릴 수 없는 동작 경고만. 한국어 기본, 문자열 주입 가능. |

**Django**: UI는 별도 프런트. Django 쪽은 `kit_core` 목록 규약·`kit_ai`·`kit_audit`·`kit_sheets` HTTP가 규약을 낸다. 확장 지점 — 테마 토큰 덮어쓰기, 컴포넌트 슬롯.
**Spring**: 같은 UI, 같은 HTTP 규약.
**시험 기준**: Storybook 타입 5 × 컴포넌트 스냅샷 / 데모의 화면 넷을 타입 다섯으로 바꿔 Playwright 캡처(1440×900, t5 390×844, 글꼴 로드 완료·애니메이션 끔·고정 시각 데이터) — 판정: ① 승인된 기준 이미지(`ui/visual/baseline/<타입>-<화면>.png`, 처음 한 번 대표가 시안 PNG와 대조해 승인)와 `toHaveScreenshot` 차이 픽셀 비율 ≤ 0.5%, ② 화면별 필수 요소(뼈대 메뉴·표 제목 줄·필터·상태 배지·주 버튼)가 `getByRole`로 모두 보이고 뷰포트 안, ③ 가로 스크롤 없음(`scrollWidth ≤ clientWidth`), ④ 요소끼리 겹침 0(필수 요소 경계 상자 교차 검사), ⑤ 콘솔 오류 0 / 접근성(axe) 심각 0 / 서버 `fields` 오류가 해당 칸에 표시.
**범위 밖**: 폼 빌더(드래그로 화면 만들기), 차트 라이브러리 수준의 차트, Django 템플릿판 UI.

### M9 결제 PG·정산

**목적**: 토스페이먼츠·포트원 결제 승인·취소·환불, 일할 계산, 기간 정산.

| 규약 | 내용 |
|---|---|
| `Gateway` | `prepare(order) -> CheckoutParams`(키트가 만든 `payment_id`·금액·상점 식별자), `complete(payment, client_result) -> PaymentResult` = **결제 결과 확인**(어댑터마다 다름: 토스는 `paymentKey`로 승인 API 호출, 포트원 V2는 `GET /payments/{paymentId}` 조회 후 금액·상태 검증), `confirm_manual(payment, payment_token)`(포트원 수동 승인 채널만 — `caps.manual_confirm`), `cancel(payment, amount, reason, idempotency_key)`, `verify_webhook(request) -> Event`, `fetch(payment)`(재조회). 어댑터 `toss`, `portone`(V2), `fake`. 각 어댑터는 `caps`(manual_confirm·partial_cancel·virtual_account 등) 선언. |
| 결제수단 | 첫 판 지원: 카드·간편결제(토스페이·카카오페이·네이버페이 — PG가 주는 범위). 가상계좌는 `waiting_deposit` 상태로 받되 첫 판 데모 범위 밖. 그 밖은 범위 밖. |
| `Payment` | `id`(= PG에 넘기는 `payment_id`/`orderId`), `tenant`, `order_ref`, `amount`, `currency=KRW`, `status`(ready·pending·waiting_deposit·paid·partial_cancelled·cancelled·failed·expired·unknown), `gateway`, `store_id`(상점·채널), `pg_tid`, `method`, `paid_at`, `receipt_url`, `raw`(마스킹), `last_event_at`(PG 이벤트 시각), `version` 상태는 M0.2 ② 전이표로 선언하고, PG 호출은 M0.2 ③ 관문. |
| `Refund` | `payment`, `amount`, `reason`, `status`(reserved·requested·completed·failed·unknown), `requested_by_user`, `idempotency_key`, `pg_cancel_id` |
| 안전 | 금액은 서버 주문에서 다시 계산해 비교(클라이언트 금액 불신). PG 응답·웹훅의 (상점·`payment_id`·주문·금액·통화·PG 거래)가 키트 `Payment`와 모두 맞아야 반영(하나라도 다르면 `mismatch`로 두고 운영 알림). 승인·환불 멱등 키. 웹훅은 서명 확인 + 내용을 믿지 않고 `fetch` 재조회 결과만 반영. 웹훅은 중복·역순 수신을 전제로 하고, 상태는 재조회 결과로만 정하므로 순서가 무관하다. 중복 처리는 웹훅에 안정 id가 있느냐로 갈린다: 안정 이벤트 id가 있으면(토스 `eventId` — 재전송에도 같은 값) 그 id로 중복을 버린다. 없으면(토스 `PAYMENT_STATUS_CHANGED`는 본문에 `eventId`가 없고, `tosspayments-webhook-transmission-id`는 보낼 때마다 새로 발급돼 중복 처리에 쓰면 안 된다 — 토스 웹훅 문서) 버리지 않고 **매번 재조회**하되 반영을 멱등으로 만든다: 재조회 결과가 저장된 상태·금액·취소 합과 같으면 판 번호를 올리지 않고 이벤트(`payments.payment.*`)도 다시 내지 않는다(변화 없음 = 아무 일 없음), 다르면 아래 판 번호 조건부 저장. 상태 변화 이벤트는 (payment, 새 상태, 새 `version`) 유일로 한 번만 나간다. `last_event_at`은 순서 판단에 쓰지 않는다(재조회 생략 근거로도 쓰지 않음). 결과 미확정(타임아웃·5xx): `unknown`으로 두고 재조회. **상태 저장은 판 번호 조건부 하나로**: 웹훅·결제 결과 확인 응답·수동 승인 응답·환불 응답·정기 재조회 — 다섯 경로 모두 PG 호출 **전에** 읽은 `Payment.version`을 들고 `UPDATE … SET status=?, …, version=version+1 WHERE id=? AND version=?`로만 쓴다. 영향 행 0이면(그 사이 다른 경로가 저장) 저장하지 않고 `fetch`로 다시 조회해 새 판으로 재시도(최대 3회, 넘으면 `unknown` 유지·재조회 작업). PG 응답을 받은 뒤 잠금 없이 덮어쓰는 경로는 없다. `Refund` 상태도 같은 방식(`Refund.version`). 정기 재조회: `pending`·`unknown`·`waiting_deposit`을 jobs가 10분마다 `fetch`(24시간 지나면 운영 알림). |
| 환불 | 환불 가능액 **예약**: `Payment` 행 `FOR UPDATE` → `결제액 − (completed + reserved + requested + unknown 환불 합)` ≥ 요청액이어야 `Refund(reserved)` 생성 → 커밋 → PG 호출(멱등 키) → 결과로 completed/failed(failed면 예약 해제). 응답 유실 시 `unknown` 유지·재조회로 확정(해제하지 않는다). 같은 `idempotency_key` 재요청은 앞 결과. 환불은 M3 `approval="human"` 도구. |
| 일할 계산 | 순수 함수 `prorate(amount, period_start, period_end, effective_at, basis=days·used_sessions, used=None, total=None, rounding=<필수 인자>)` → `{used, refundable}`. 키트는 계산 기본 연산만 — 반올림 단위·위약금·학원법 환불 기준 같은 업종 정책은 고객(데모는 `example/policies.py`)이 정한다. 벡터로 고정. |
| 정산 | `SettlementPeriod`(기간·상태 open·closing·closed), `SettlementLine`(정산 대상·매출·환불·수수료·지급액). 수수료 계산은 확장 지점 `fee_rule(line)`(기본 0). 마감은 M12 작업(jobs 필수), 마감 뒤 수정은 조정 줄로만. 정산서는 M10. |
| 이벤트 | `payments.payment.paid`, `payments.payment.cancelled`, `payments.refund.completed`, `payments.settlement.closed` |

**Django**: `kit_payments`. 확장 지점 — 주문 해석(`resolve_order(order_ref) -> amount, name`), 수수료 규칙, 환불 정책, 정산 대상 분류.
**Spring**: `kit-payments` — 같은 `Gateway` 인터페이스, WebClient.
**시험 기준**: fake 어댑터와 PG 공식 문서 예시로 만든 응답 고정본(`spec/vectors/payments/recorded/<pg>/`, HTTP 가짜 서버가 재생 — 실계정 샌드박스 녹화로 교체는 L01)으로 결제 결과 확인(토스 승인 / 포트원 조회 검증)·부분 취소·전체 취소 / 금액 조작·다른 상점·다른 `payment_id` 응답 거부 / 웹훅 위조 거부, 같은 웹훅 2번·역순(취소 → 결제) 수신해도 최종 상태 같음 / `eventId` 없는 `PAYMENT_STATUS_CHANGED`를 전송 id만 바꿔 3번 → 재조회 3회, 상태 저장·`payments.payment.paid` 이벤트는 각 1회, `eventId` 있는 이벤트 재전송 → 재조회 없이 버림 / 승인 응답 타임아웃 → `unknown` → 재조회로 paid / 동시 환불 2건(합이 결제액 초과) → 1건만 예약 / 환불 PG 성공 후 응답 유실 → `unknown` 유지, 재조회로 completed, 재요청해도 PG 취소 1회 / 갱신 순서 시험(장벽으로 끼워 넣기): A가 `paid` 조회 뒤 멈춤 → B(취소 웹훅)가 `cancelled` 저장 → A 저장 시도 → 영향 행 0 → 재조회 → 최종 `cancelled`(되돌림 0), 정기 재조회와 환불 응답이 겹쳐도 같음 / 일할 벡터(월 중간 해지, 회차제, 반올림 인자별) / 마감 뒤 수정 거부.
**범위 밖**: 정기결제(빌링키), 에스크로, 현금영수증·세금계산서 발행, 해외 결제.

### M10 문서 PDF·전자서명

**목적**: 견적서·정산서 같은 문서를 번호를 매겨 PDF로 발행하고, 링크로 서명을 받아 증적을 남긴다.

| 규약 | 내용 |
|---|---|
| `DocumentTemplate` | `key`(quote·invoice·settlement·contract), `version`, `html`(Django 템플릿), `css`, 글꼴 내장(Pretendard·Noto Sans KR) |
| 렌더링 경계 | 템플릿 HTML·CSS는 코드 저장소에서 온 것만(화면에서 편집 안 함), 데이터 값은 자동 이스케이프. WeasyPrint `url_fetcher`는 허용 자원만: 키트 정적 폴더의 글꼴·이미지(경로 정규화 뒤 접두 비교)와 `StoredFile` 키(`kit-file:<id>` 스킴, 같은 테넌트·권한 확인)뿐 — `file://`·`http(s)://`·`data:` 이외 스킴 거부, 외부 URL 거부. 렌더링은 별도 프로세스(워커 작업)에서 시간 30초·메모리 512MB 상한(넘으면 죽이고 `render_failed`). Spring openhtmltopdf도 같은 규칙(`FSUriResolver`). 바깥 URL은 관문(M0.2 ③)도 부르지 않고 거부한다. |
| `Document` | `id`, `tenant`, `type`, `number`(테넌트·연도·종류별 연번 `Q-2026-0001`), `data`(발행 때 스냅숏), `template_version`, `file`(M11), `sha256`, `status`(draft·issued·signed·void), `issued_at` |
| 서명 요청 | `SignRequest(document, document_sha256, signer_name, signer_contact, token_hash, expires_at, status: sent·viewed·signed·declined·expired·locked)`. 요청은 발행된(`issued`) 문서의 그 판 해시에 묶인다 — 문서가 다시 발행되면 옛 요청은 무효. 링크는 notify로. 열람·서명 때 **연락처 통제 확인**(그 연락처로 받은 6자리 코드, 해시 저장·5분·5회 틀리면 `locked`·재발송 시간당 3회). 이 확인은 연락처를 쥔 사람임을 보일 뿐 실명 신원 확인이 아니다 — 문구·증적에도 그렇게 적는다. |
| 서명 방식 동의 | 서명 전 「전자적 방식으로 서명하는 데 동의」 문구를 보이고 체크를 받는다(`consent_text`·판 저장). 화면에 서명할 문서(그 해시의 PDF)를 끝까지 보여 준 뒤에만 서명 버튼. |
| `Signature` | `request`, `method`(draw·typed), `image`, `ip`, `user_agent`, `signed_at`, `consent_text`, `consent_version`, `document_sha256`, `contact_verified_at` |
| 완료본 | 원본 PDF + 서명 쪽 + 증적 쪽(요청·열람·코드 확인·동의·서명 시각, 원본 해시, 확인 방식) → 새 PDF와 해시. 감사 해시 사슬에 기록. 완료본은 서명자에게 notify로 교부(내려받기 링크 30일) — 교부 기록 남김. |
| 증거 검증 | `kit_documents verify <파일>`: 완료본 해시가 기록과 같은지, 원본 해시가 요청에 묶인 해시와 같은지, 감사 사슬이 이어지는지를 검사해 보고서를 낸다. 한계(실명 미확인·간이 전자서명)도 보고서에 적는다. |
| 이벤트 | `documents.document.issued`, `documents.sign.completed` |

**Django**: `kit_documents`. 확장 지점 — 템플릿, 번호 형식, 서명 페이지 문구.
**Spring**: `kit-documents` — openhtmltopdf + 같은 표.
**시험 기준**: 같은 데이터·판이면 같은 내용 — 판정: `pdftotext` 추출 텍스트가 기준 텍스트(`spec/vectors/documents/*.txt`)와 정확히 같고, `pdffonts` 결과 모든 글꼴이 `emb=yes`이며 Pretendard/Noto Sans KR 부분집합만, 쪽 수 같음(PDF 바이트 해시는 생성 시각 때문에 비교하지 않는다) / 템플릿에 `<img src="file:///etc/passwd">`·`http://169.254.169.254/` → 렌더링 결과에 그 내용 없음·요청 0 / 무한 루프 CSS(거대 표) → 30초에 `render_failed` / 연번 동시 발행 중복 0 / 코드 5회 틀리면 잠김 / 재발행 뒤 옛 서명 요청 거부 / 서명 뒤 원본 해시 바뀌면 `verify` 실패 / 만료 링크 거부 / 완료본 교부 기록.
**범위 밖**(D2): 공동인증서 등 인증서 기반 전자서명, 외부 전자계약 서비스 연동, 문서 편집기.

### M11 파일 저장소

**목적**: 로컬·S3 호환 저장소를 한 인터페이스로 쓰고, 권한 확인 뒤 서명된 주소로 주고받는다.

| 규약 | 내용 |
|---|---|
| `StorageBackend` | `put(key, stream, content_type)`, `open(key)`, `delete(key)`, `signed_url(key, method=GET·PUT, expires=300, filename=None)`. 어댑터 `local`(HMAC 서명 + Django 뷰), `s3`(AWS·NCP Object Storage·R2·MinIO), `fake`. |
| `StoredFile` | `id`, `tenant`, `key`(`<tenant>/<purpose>/<ULID>`), `name`, `size`, `content_type`, `sha256`, `owner`, `purpose`, `related`, `retain_until`, `status`(pending·ready·deleted) |
| 올리기 | 서명된 PUT은 **임시 키** `<tenant>/_incoming/<ULID>`에만(300초, `Content-Length` 상한·`Content-Type` 서명에 포함) → `complete` 호출 → 서버가 임시 객체를 **한 번 읽으며** 크기·해시·형식을 계산하는 동시에 같은 바이트를 **불변 키** `<tenant>/<purpose>/<ULID>`로 올린다(스트리밍 멀티파트 업로드) → 해시·크기가 맞으면 ready, 틀리면 불변 키 객체 삭제. 검증한 바이트와 불변 키 바이트가 같은 스트림이라 검증과 복사 사이에 임시 객체를 덮어써도 소용없다(버킷 버전 관리·S3 호환 저장소의 조건부 복사 지원 여부에 기대지 않는다). 최적화로 서버 쪽 `CopyObject`를 쓸 때는 버전 관리가 켜진 버킷에서 검증한 `VersionId`를 `x-amz-copy-source`에 고정하거나 `x-amz-copy-source-if-match`(검증 때 ETag)를 걸고, 복사본을 다시 읽어 해시를 재확인한 뒤에만 ready — 이 길은 설정 `STORAGE_SERVER_COPY=True`일 때만. 임시 객체 삭제. 불변 키에는 PUT 서명 주소를 내지 않으므로 ready 뒤 덮어쓸 수 없다. 처리 안 된 임시 객체는 하루 뒤 정리(버킷 수명 주기 규칙). 허용 형식·최대 크기는 purpose별. |
| 권한 | 서명 주소 발급 전 perm `check`. 주소에 테넌트 접두어 강제. |
| 이벤트 | `storage.file.ready`, `storage.file.deleted` |

**Django**: `kit_storage`. Django `Storage` API와 별개(미디어 필드는 `KitFileField`가 `StoredFile`을 가리킨다). 확장 지점 — purpose 정책.
**Spring**: `kit-storage` — AWS SDK v2 S3 Presigner.
**시험 기준**: MinIO 컨테이너로 서명 PUT·GET / 만료 주소 거부 / 다른 테넌트 키 서명 거부 / 크기·해시 불일치 시 ready 안 됨 / `complete` 뒤 살아 있는 PUT 주소로 다시 올려도 ready 파일의 바이트·해시 그대로(임시 키에만 써짐) / 경합 시험: fake 저장소가 `complete`의 읽기 도중(첫 청크 뒤) 임시 객체를 다른 바이트로 바꿔도 불변 키 바이트의 해시 = 기록된 `sha256` / `STORAGE_SERVER_COPY=True`에서 검증 뒤 덮어쓰기 → 조건부 복사 실패 또는 재확인 불일치로 ready 안 됨 / 불변 키로 PUT 서명 요청 거부.
**범위 밖**: 바이러스 검사, 이미지 변환·썸네일, CDN.

### M12 예약 작업

**목적**: 정산 마감·리마인더 같은 주기 작업을 DB 잠금으로 한 번만 돌리고 기록한다.

| 규약 | 내용 |
|---|---|
| 선언 | `periodic(key, cron="0 2 * * *", tz="Asia/Seoul", missed="run_once"·"skip", timeout=600, scope="tenant"·"global")`. 기본 `tenant`: 테넌트마다 따로 돈다. `global`은 테넌트 문맥 없이 한 번(예: 감시·키 재암호화). `single` 테넌시에서는 기본 테넌트 하나. |
| `JobRun` | `key`, `tenant`(global이면 null), `run_slot`(NULL 없는 실행 구분 키: 하위 실행은 `t:<tenant_id>`, 부모·global은 `*` — 문자열, NOT NULL), `parent`(테넌트 하위 실행이면 부모 회차), `scheduled_for`, `started_at`, `finished_at`, `status`(running·ok·failed·timeout·skipped), `error`, `output`(요약) 상태·임대는 M0.2 ②, 본문 오류 분류는 M0.2 ①. |
| 실행 | 코어 워커가 돈다. `scope=tenant` 작업은 회차마다 부모 `JobRun(tenant=null)` 하나가 그 시점 `active` 테넌트마다 하위 `JobRun`을 만들고, 하위 실행은 `with_tenant`로 돈다(한 테넌트 실패가 다른 테넌트를 막지 않음, 부모 상태는 하위 집계). 유일 제약: 조건 없는 일반 유일 제약 하나 `(key, run_slot, scheduled_for)` — `run_slot`에 NULL이 없으므로 부모·global·하위 모두 같은 제약으로 막힌다. 부분(조건부) 유일 인덱스는 쓰지 않는다 — Django `UniqueConstraint.condition`은 MySQL·MariaDB에서 지원되지 않아 무시되므로 3절 지원 DB 전부에서 성립하지 않는다. 행 생성은 `INSERT`(유일 위반이면 이미 다른 워커가 만든 것으로 보고 넘어감). 실행은 임대(`locked_until`, timeout + 여유)로 집는다 — 임대가 끝난 `running`은 죽은 것으로 보고 다시 집는다. 그래서 작업 본문은 다시 돌아도 같은 결과여야 한다(멱등 의무, 외부 효과는 M0 「외부 효과」 — 멱등 키 `job:<key>:<tenant>:<scheduled_for>`). 실패 재시도 횟수 설정. |
| 일회성 | `schedule_at(func_path, at, args)` — 리마인더(예약 하루 전 알림). Outbox 위에 얹는다(같은 트랜잭션에 행을 쓴다). |
| 운영 | `manage.py kit_jobs list|run <key>|history`. 실패는 notify로 운영자에게(M14). |
| 이벤트 | `jobs.run.failed` |

**Django**: `kit_jobs`. 확장 지점 — 작업 등록.
**Spring**: `kit-jobs` — ShedLock 방식 잠금 + 같은 `JobRun` 표.
**시험 기준**: FixedClock으로 놓친 실행 정책 / 워커 둘에 실행 1회 / 테넌트 셋 × 같은 작업 → 하위 실행 3건(충돌 없음), B 실패해도 A·C ok, 같은 회차 부모·global·하위를 워커 둘이 동시에 만들기(장벽으로 맞춰 실제 DB에서 경합) → 각 1행만(PostgreSQL·MySQL 8.4 CI 서비스 컨테이너 각각 — SQLite 대체 금지) / 실행 중 워커 죽임 → 임대 만료 뒤 재실행, 외부 효과(fake 발송) 1회 / timeout 기록 / 일회성 작업 취소.
**범위 밖**: 작업 흐름(DAG), 분산 큐, 화면에서 cron 편집.

### M13 개인정보 보호

**목적**: 마스킹·필드 암호화·보관 기간 파기·열람 기록을 모델 선언으로 건다.

| 규약 | 내용 |
|---|---|
| 개인정보 표시 | 필드에 `pii=name·phone·email·address·birth·account·rrn` 표시. 표시된 필드는 API·엑셀·감사·로그·AI 입력에서 기본 마스킹. 이 층은 M0 「필드 공개」(허용 목록·`read_scope`·`secret`) 위에 얹힌다 — privacy를 꺼도 필드 공개 규칙은 그대로 돈다. |
| 마스킹 | `홍*동`, `010-****-1234`, `ho***@example.com`, 주소 동까지, 계좌 뒤 4자리. 벡터로 고정. 전화는 M0.2 ⑥ `PhoneNumber.masked()`. |
| 해제 | `privacy.reveal` 스코프가 있어야 원문. 원문 열람마다 감사(`privacy.revealed`). |
| 접속기록 | 개인정보처리시스템 접속기록 `AccessLog`(감사와 별도 표, 추가만): 계정(`user_id`·`actor_display`), 접속 일시, 접속지(IP), 처리한 정보주체 식별 정보(대상 `target_type/id` — 개인정보 원문은 넣지 않는다), 수행 업무(조회·원문 열람·수정·삭제·**다운로드**·가져오기·내보내기). 다운로드·내보내기는 건수와 사유(입력 필수 — 설정으로 끌 수 있음)를 남긴다. 보관: 기본 1년, 설정 `ACCESS_LOG_RETENTION="2y"` — 5만 명 이상 처리, 고유식별정보·민감정보 처리 시스템은 2년 이상(안전성 확보조치 기준 제8조①). 점검: `kit_privacy access-review` 보고서(대량 다운로드·업무 시간 밖 조회 표시) — 점검 주기는 고객 내부관리계획에서 정한다(2025-10 개정으로 「월 1회」가 내부관리계획 사항이 됨, 납품 전 고시 원문 재확인). 위변조 방지: 행 해시 사슬(M4 `HASH_CHAIN`) 필수 + 백업 별도 보관, 기록 수정·삭제 API 없음. |
| 암호화 | `EncryptedField`(AES-256-GCM, 값 앞에 키 id). 키 묶음은 환경 변수(또는 고객 KMS 확장 지점), 회전 명령 `kit_privacy rotate`: 새 키로 쓰기 → 옛 값 일괄 재암호화(작업, 진행률 기록) → 옛 키로 된 값 0 확인 뒤 `kit_privacy retire <kid>`로 **운영 키 묶음에서 제거**(남아 있으면 거부). 제거한 키는 바로 없애지 않고 복구용 키 보관소(`KIT_RECOVERY_KEYS` — 운영 환경 변수 밖, 고객이 오프라인·별도 비밀 저장소에 두는 묶음, 위치는 인수 문서)로 옮긴다. 그 키로 된 암호문이 들어 있을 수 있는 마지막 백업이 보관 주기(최대 6개월, M14)로 사라진 뒤에만 `kit_privacy destroy <kid>`가 허용된다(`retired_at + 백업 최대 보관 기간` 이전이면 거부). 백업은 재암호화하지 않는다(백업은 불변으로 둔다). 복원 절차는 복구 키를 일시 적재 → 복원 → `kit_privacy rotate`로 현재 키 재암호화 → 복구 키 내림. 정확히 일치 검색은 HMAC 블라인드 인덱스 필드 — 인덱스 키는 암호화 키와 별개, 바꾸면 인덱스 전체 재계산(`kit_privacy reindex`). 키는 로그·오류·`kit_check` 출력에 나오지 않는다. |
| 보관 정책 | `RetentionPolicy(model, basis_field, period, action=delete·anonymize·archive, filter, legal_hold)`. M12 매일 작업(jobs 필수 — 없으면 정책 등록 시 오류). `PurgeLog`(정책·건수·시각). 적용 범위: 원본 행만이 아니라 그 정보주체에 딸린 키트 데이터 — `AiRun` 입력·출력, `Proposal.payload/draft_text`, `Message.vars`·본문, `ImportJob` 원본·오류 파일, `StoredFile`(관련 객체), `Document.data`(법정 보관 대상이 아니면) — 를 `subject_links(obj)` 확장 지점으로 모아 같이 파기. 법정 보관 대상(전자상거래 계약·결제 기록 5년 등, 정책 기본값 표)은 `legal_hold`로 파기 대상에서 분리해 기간 끝까지 접근을 `privacy.reveal`로 제한하고, 기간이 끝나면 파기. 백업: 백업 안의 파기 대상은 백업 보관 주기(최대 6개월, M14)가 지나면 사라진다. 그 사이 복원에 대비해 **파기 원장** `PurgeLedger`를 DB 밖, 복원 대상과 독립된 곳에 추가 전용으로 쓴다 — 기본은 고객 지정 저장소의 별도 접두어 `_purge-ledger/<날짜>.jsonl`(백업 경로·운영 DB와 분리, 객체 잠금이 되는 저장소면 켬). 줄마다 `{tenant, model, pk, policy, action, purged_at, files:[키]}`(개인정보 원문 없음 — 내부 기본 키만), 파기 트랜잭션 커밋 전에 원장 쓰기를 먼저 하고(원장 쓰기 실패 시 파기 중단), DB의 `PurgeLog`는 요약용. 복원 흐름: 복원 직후 앱은 `PURGE_REPLAY_PENDING` 표시로 기동해 `/readyz` 503·`kit_check` 실패 → `kit_privacy reapply-purges --ledger <위치> --since <백업 시각>`이 원장의 대상을 다시 파기(이미 없는 행은 건너뜀)·파일 삭제 → 표시 해제 → 그때서야 서비스 재개. `ops/restore-check.sh`가 이 단계를 강제한다. |
| 주민번호 | 기본 저장 금지. `rrn` 필드는 `legal_basis`(법령명·조문 — 개인정보 보호법 제24조의2①의 「법률·대통령령 등에서 구체적으로 요구·허용」 근거) 인자가 있어야 선언되고, 없으면 시스템 점검 오류로 마이그레이션·기동 실패. 근거가 있어도 암호화 강제, `privacy.reveal` + 사유 입력 필수. 「설정에서 허용」만으로는 열 수 없다. |
| 이벤트 | `privacy.revealed`, `privacy.purged` |

**Django**: `kit_privacy`. 확장 지점 — 마스킹 규칙, 정책, 익명화 값.
**Spring**: `kit-privacy` — JPA `AttributeConverter` 암호화 + Jackson 마스킹 직렬화기.
**시험 기준**: 마스킹 벡터 / privacy 앱을 빼도 `secret`·허용 목록 밖 필드가 API·MCP·엑셀에 없음 / 키 회전 뒤 옛 값 읽힘·새 값 새 키, 재암호화 전 `retire` 거부·뒤 성공, 백업 → 회전·retire → 그 백업 복원 시 복구 키로 읽힘, 백업 보관 기간 전 `destroy` 거부 / 백업 → 수강생 파기 → 백업 복원 → `reapply-purges` 전에는 `/readyz` 503, 뒤에는 파기된 행·파일 0 / 블라인드 인덱스 검색 / 보관 기간 지난 행만 파기, 딸린 AiRun·Message·오류 파일·첨부까지 파기, `legal_hold` 결제 기록은 남음, 감사는 남되 개인정보 빠짐 / `legal_basis` 없는 `rrn` 필드 선언 → 시스템 점검 오류 / 엑셀 내보내기 → 접속기록에 다운로드·건수·사유 / 접속기록 행 하나를 DB에서 고치면 사슬 검사 실패 / 스코프 없이 원문 요청 403.
**범위 밖**: 개인정보 처리방침 문서 생성, 정보주체 열람 청구 처리 화면, DB 전체 암호화.

### M14 납품 운영 템플릿

**목적**: 고객 서버에 올리고, 백업하고, 상태를 지켜보는 표준 묶음.

| 구성 | 내용 |
|---|---|
| `ops/django/Dockerfile` | 다단계, uv, 비루트 사용자, `vendor/` 휠만으로 설치 |
| `ops/django/compose.yml` | app(gunicorn)·worker(`kit_worker`)·watchdog(`kit_watchdog`)·db(PostgreSQL)·caddy(TLS 자동)·minio(선택) |
| 설정 점검 | `manage.py kit_check` — DEBUG·SECRET·서명 키·암호화 키·외부 어댑터 fake 여부·TLS·백업 설정 확인, 실패 시 0 아닌 종료 |
| 백업 | `ops/backup.sh`: pg_dump + 파일 저장소 → 고객 지정 S3/외장 경로, 일 7·주 4·월 6 보관, 복원 시험 스크립트 `restore-check.sh`(복구 키 적재 → 복원 → `reapply-purges` → 재암호화 → 기동 순서 강제). 파기 원장 `_purge-ledger/`와 복구용 키는 백업 경로와 다른 곳에 둔다. |
| 상태 감시 | `/healthz`·`/readyz`. 감시는 워커 밖의 별도 프로세스: compose의 `watchdog` 서비스(같은 이미지, `manage.py kit_watchdog` 5분 주기 루프 — 워커와 다른 컨테이너, `restart: always`) 또는 compose 없는 서버면 systemd 타이머 `kit-watchdog.timer`. 확인: 워커 박동(`WorkerHeartbeat` 90초 이내)·디스크·백업 나이·Outbox dead·작업 실패·`unknown` 결제/메시지. 알림은 Outbox를 거치지 않고 감시 프로세스가 직접 보낸다(워커가 죽어 있어도 나가도록 — 메일 SMTP 직접 + 선택 SMS). 같은 문제는 1시간에 1번만 다시 알림. |
| 인수 문서 | `ops/HANDOVER.md` 틀: 접속·계정·백업 위치·복원 순서·외부 계정 목록·연락처 |

**Spring**: `ops/spring/` — 같은 compose, Actuator 상태.
**시험 기준**: 데모를 compose로 빈 VM에 올려 `kit_check` 통과 / 백업 → 새 DB 복원 → 데모 E2E 통과 / `docker compose stop worker` 뒤 **10분 이내**(박동 90초 + 감시 주기 5분 + 여유) 운영자 메일(시험용 SMTP 포획기 MailHog로 확인) 1통, 30분 동안 같은 알림 추가 0 / 감시 컨테이너를 끄면 `/readyz`는 그대로(감시는 상태 판정에 끼지 않음).
**범위 밖**: 쿠버네티스, 다중 서버 고가용성, 관제 SaaS 연동.

---

## 5. 의존 그래프

```
core ──┬── audit ── perm ──┬── auth ── mcp
       │                   ├── sheets ←─ jobs+storage(대용량 내보내기)
       │                   ├── storage ── documents ←─ notify
       │                   └── ai ←─ jobs(주기 규칙), notify, mcp(연결 목록)
       ├── notify
       ├── jobs ──┬── payments(재조회·정산 마감)
       │          ├── privacy(파기·재암호화)
       │          └── ai(주기 규칙)
       └── ops ←─ jobs, notify, storage
ui ←─ spec/openapi (core 목록·audit·ai·sheets·storage)
```

모듈 의존은 「반드시」(없으면 설치 시 시스템 점검 오류)와 「기능별 필수」(그 기능만 없음 — 호출 시 501 `feature_unavailable`, 해당 설정·선언이 있으면 `kit_check`·시스템 점검 오류)로 나눈다. jobs는 core 위에 얹힌 얇은 앱이라, 기능별 필수로 요구될 때 함께 켜는 것을 기본 설치 안내로 한다.

| 모듈 | 반드시 | 기능별 필수 (그 기능 → 필요 모듈) | 있으면 쓴다 |
|---|---|---|---|
| core | — | — | — |
| audit | core | — | privacy(마스킹) |
| perm | core, audit | — | — |
| auth | core, perm, audit | — | — |
| mcp | auth, perm, audit | `approval="human"` 도구 → ai | privacy |
| ai | core, perm, audit | 주기 트리거 규칙 → jobs / 「발송」 액션 → notify | mcp, privacy |
| notify | core | — | audit |
| sheets | core, perm, audit | 10만 줄 초과 내보내기 → jobs, storage / 오류 파일 내려받기 → storage(없으면 응답 본문으로 직접) | privacy |
| ui | spec/openapi | — | — |
| storage | core, perm | — | — |
| jobs | core | — | notify |
| payments | core, audit, perm, jobs(재조회) | 정산서 → documents / 환불 승인 → ai | — |
| documents | storage, audit | 서명 요청 → notify | — |
| privacy | core, audit, jobs(파기·재암호화) | 첨부 파기 → storage | — |
| ops | core | 감시 알림 → notify(채널 설정만, 워커 비의존) | jobs, storage |

## 6. 구현 순서 (티켓)

각 티켓은 데모 앱 `django/example/`(booking-settlement: 학원 수강 예약·결제·정산)에서 끝까지 도는 조각 하나다. 완료 조건은 「단위 시험 + 데모 시나리오 시험 + `spec/` 규약 갱신」. 기반 기능만 있는 티켓은 두지 않는다 — 기반은 그것을 처음 쓰는 사용자 시나리오 티켓에 붙인다.

### 6.1 Django — 바탕·핵심

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| K01 | 저장소 뼈대: `django/` 패키지(uv·pytest·ruff·mypy·CI — 3절 지원 행렬 조합), `spec/` 틀, 데모 프로젝트에 빈 `kit_core` 설치·`/healthz` 200 | — |
| K02 | 코어 테넌트·주체: `Tenant`·`Membership`·`Principal`(`iss`·`user_id` 포함)·문맥 해석(불일치 거부·활성 멤버십)·`TenantScoped`(기본 매니저 거름, base 매니저는 거르지 않음, `get_scoped`·`scoped_update`·`scoped_bulk_*`, AST 검사기 `tools/check_tenancy.py`), single/multi. 데모 `Course`·`Booking` 모델이 테넌트로 갈리고 우회·교차 FK 시험 벡터 통과 | K01 |
| K03 | 코어 목록 규약 + 오류 형식 + 필드 공개: `ListSpec`(허용 필드·`read_scope`·`secret`·안정 정렬, 검색·필터·정렬·집계에도 필드 권한), 데모 `GET /api/bookings` 검색·필터·정렬·쪽, 학생 연락처는 `read_contact` 없으면 출력·검색·필터 모두에서 빠짐, 벡터 | K02 |
| K04 | 감사 최소: `AuditEvent`·`SecurityEvent`(별도 연결)·`track`·요청 문맥·`HASH_CHAIN`(행 해시 사슬과 끊김 검사 명령 — K29·K30이 쓴다), 데모 예약 수정 → `GET /kit/audit/booking/<id>` 타임라인, 롤백된 거부도 보안 기록에 남음 | K02 |
| K05 | 권한 스코프·역할: `Role`·배정·`check`·`@require_scope`·보호 규칙(위임 상한·전역 역할·owner 잠금), 데모 viewer는 목록만·staff는 수정, admin이 자기 역할 넓히기 거부 | K03, K04 |
| K06 | 권한 객체 규칙: `@rule` 짝·`filter`, 데모 「담당 강사만 자기 수업 예약 수정」, 거부 보안 기록 | K05 |
| K07 | 인증 세션 로그인: 비밀번호·잠금·TOTP 선택·로그아웃(POST)·비밀번호 재설정·최근 인증·CSRF 경계, `Principal` 연결, 데모 관리자 로그인·재설정 메일(콘솔 백엔드) | K05 |
| K08 | 인증 소셜: `ProviderCaps` — 구글(OIDC)·카카오(OAuth+사용자 API)·네이버(OAuth+`/v1/nid/me`), 가짜 제공자 셋(공식 문서 예시 응답 고정본), 외부 신원 연결·해제(최근 인증), authkit `login`·`testing` 이식. 실제 개발자 앱 로그인은 L03 | K07 |
| K09 | 인증 자원 서버: authkit `tokens`·`resource`·`django` 이식, `TRUSTED_ISSUERS`·`FederatedSubject(iss, sub)`·`FederatedClient`·클라이언트 서비스 역할, 외부 issuer 토큰으로 데모 API 호출 | K05 |
| K10 | 인증 인가 서버: authorize(PKCE·`resource`)·token(`resource` 결속)·ID 토큰(RS256)·JWKS·메타데이터·클라이언트·동의·리프레시 패밀리·회수(`GrantVersion`·`gv` 불일치 거부·`kit_keys revoke` 는 DB 키 직접 조회로 유예 0)·비밀 해시 저장, CIMD(SSRF fetcher). 데모가 자기 토큰을 발급해 K09 검증으로 통과 | K08, K09 |
| K11 | MCP 뼈대: Streamable HTTP 전송(202·405·400·413·Origin·판 헤더·2025-03-26 배치)·`@tool`·스코프 거르기·`aud` 검사·감사, 데모 `list_bookings` 도구를 K10 토큰으로 호출(claude.ai CIMD 고정본 클라이언트로 자동 시험), MCP 적합성 벡터 | K10 |
| K12 | MCP 모델 도구·재확인: `ModelToolset`(읽기 필드는 `list_spec`, `write_fields`·서비스 함수 경유·삭제는 `actions`·keyset cursor), `confirm_token`(`user_id` 결속), 데모 `update_booking`(메모·시간만 쓰기, confirm) — 상태·금액 필드 거부 | K11, K06 |

### 6.2 Django — 1차

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| K13 | 알림 메일 + Outbox·워커: `Outbox`(같은 트랜잭션·임대·재조회·dead)·`kit_worker`·박동·`/readyz`, `Template`·`Message`·smtp·fake. 데모 「예약 확정 메일」 — SMTP 일시 장애 뒤 재처리로 1통, 커밋 직후 프로세스 죽여도 다음 워커가 보냄 | K02, K04 |
| K14 | 알림 SMS·알림톡(첫 대행사 솔라피 — D4): solapi 어댑터(`disableSms=true`, 문서 예시 고정본)·키트 대체 발송·채널별 정책(알림톡 광고 거부)·EUC-KR 길이 벡터·접수/전달 상태·Outbox 지연 상태 조회로 웹훅 누락 복구(jobs 비의존)·결과 웹훅(서명 `X-Solapi-Signature` 검증·테넌트 결속·조회로 확인 — 위조 통보로 대체 발송 0건)·예약 취소/변경, 데모 수업 하루 전 알림톡(Outbox `due_at`, fake 채널). 실발송은 L02 | K13 |
| K15 | 예약 작업: `periodic`(`scope=tenant`·`global`)·`JobRun`(테넌트 하위 실행·NULL 없는 `run_slot` 유일 제약·임대·멱등 키, PostgreSQL·MySQL 실제 DB 경합 시험)·`schedule_at`·`kit_jobs`, 데모 「매일 02:00 테넌트별 미결제 예약 만료 처리」 + K14 리마인더를 `schedule_at`으로 옮김 | K14 |
| K16 | 엑셀 내보내기: `SheetSpec`·xlsx/CSV 스트리밍(수식 방지)·양식 파일·필드 공개 적용, 데모 예약 목록 내보내기(목록 필터 그대로) | K05 |
| K17 | 엑셀 가져오기: `ImportJob`(상태 열거형과 전이표 일치 — `committing` 포함)·자원 제한·미리보기·줄 오류(좌표 벡터)·확정 재검증·잠금·`save_row` 서비스·오류 파일 권한·보관, 데모 수강생 일괄 등록 | K16, K06 |
| K18 | AI 실행: `LlmProvider`(anthropic·openai — 문서 예시 고정본, fake)·용도 경로·`PromptVersion`·`AiRun`·비용 예약/정산·월 한도·미정산 예약 정리(워커), 데모 대시보드 `summary.daily`(fake 제공자, 화면 버튼으로 실행). 실 LLM 호출은 L04 | K05, K13 |
| K19 | AI 승인 큐: `Action`·`Proposal`(요청자·`requested_scopes`·`rule` nullable·조건부 전이·실행 권한(근원 ∩ 승인자 ∩ 객체 규칙)·실행 재검사·멱등 키)·승인/반려/초안 수정(웹 세션만)·자기 승인 금지·HTTP, MCP `approval="human"` 도구 경로, 데모 「문의 답장 초안 → 다른 직원 승인 → 메일 발송」 | K18, K13, K12 |
| K20 | AI 자동화 규칙: `Rule`(트리거·조건·mode·스코프)·`Proposal.rule` FK 추가·auto 경로(`decision_kind=auto`·자동 자격 재확인, `approval="human"` 액션은 언제나 사람 승인)·집계·켜기/끄기·연결 목록 API·`AiAuthored`, 데모 규칙 넷(신규 예약 분류, 미납 독촉 초안, 결석 연락 초안, 일일 요약 — 주기 트리거는 jobs) | K19, K15 |
| K21 | UI 토큰·뼈대: `ui/` 패키지·테마 다섯·`AppShell` 다섯·Storybook, 데모 프런트(Next.js) 빈 대시보드가 다섯 타입으로 바뀜 | K03 |
| K22 | UI 목록·상세: `DataTable`·`FilterBar`·`ExportButton`·`Form`·`Timeline`·`createKitClient`, 데모 list·detail 화면 | K21, K16, K04 |
| K23 | UI 대시보드·자동화·가져오기: `StatTile`·`TrendChart`·`AiSummaryCard`·`NextActionBox`·`ConnectionList`·`RuleCard`·`RunLog`·`AiBadge`·`ImportWizard`, 데모 dashboard·automation 화면, 타입 다섯 캡처(M8 판정 기준) | K22, K20, K17 |
| K24 | 납품 묶음: 태그 빌드·`tools/kit-vendor`(휠 + sdist·npm tgz·`SHA256SUMS`를 고객 저장소 `vendor/`로, 선택 `--with-deps`는 제3자 의존성까지 휠하우스·npm 캐시로 묶음)·변경 기록. 완료 판정 둘: ① 기본 묶음 — 깨끗한 컨테이너에서 네트워크를 공개 레지스트리(PyPI·npm)만 허용하고 샌드코프 GitHub·패키지 레지스트리·ssh는 차단한 채 데모 백엔드·프런트 빌드·시험 통과, ② `--with-deps` 묶음 — 네트워크 완전 차단 상태에서 같은 빌드·시험 통과. 1차 납품은 이 티켓부터 가능 | K23 |

### 6.2b Django — 코어 도메인 도구 (사슬 C 뒤·Slot 사슬(6.2a) 앞 — D7)

차례: 사슬 C(K21–K24) → **이 사슬**(Y01–Y07) → Slot 사슬(6.2a X01–X04) → 사슬 D(6.3). 두 사슬 모두 `ai`·`notify` 코드를 옮기고 Slot 검사가 ① 오류 체계를 쓰므로 나란히 돌리지 않는다. 이 사슬 안도 같은 파일(`ai/`·`notify/`·`core/worker.py`)을 많이 만져 한 줄로 돈다(아래 「앞 티켓」은 실제 의존, 실행은 번호 순). 모든 행의 완료 조건에 공통으로: 기존 시험이 그대로 통과(의도한 변경은 M0.2 「옮길 때 동작 보존」 C1–C8만), 규칙의 **입구마다 시험**, `spec/modules/core.md`·벡터 갱신.

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| Y01 | 오류 체계: `KitError` 갈래 여섯(`Rejected.at`·`Transient.retry_after`)·`as_kit_error`·`http_answer`·`worker_outcome` 한 곳, 지금 오류 전부를 갈래로 옮김(M0.2 ① 표 — `ToolError`·Outbox `Retry`/`GiveUp`/`Uncertain`·notify `TemporaryError`/`PermanentError`/`UncertainError`·`CellError` 포함), Outbox 워커·`kit_jobs`·MCP·키트 ninja 라우터가 그 함수만 부름, `Http404`·`PermissionDenied` banned-api, 갈래 훑기 시험·오류표 대조 시험(코어 오류표에 「갈래」 칸), 같은 `code` 다른 갈래 → 시작 검사 오류. 데모 「예약 수정 충돌」 — 같은 `Conflict`가 HTTP 409·MCP `isError`·Outbox 처리기 `dead`(재시도 0, C1)로 나옴 | K24 |
| Y02 | 전이표 바탕 + 임대 합치기(코어·jobs·sheets): `core.transitions`(`StateMachine`·`Edge`·`kinds`·`can`/`check`·`transition`·`claim`/`owned`/`claim_batch`·`as_table`·`IllegalTransition`), 시작 검사(열거형 = `kinds`, 끝 상태 간선), `tools/check_transitions.py`(+ 검사기 시험), `Outbox`·`JobRun`·`ImportJob`·`AiRun` 전이표와 `transitions.json` 벡터, 워커·`jobs/runner.py`·`sheets/importing.py` 임대를 `claim`으로(`ImportJob.attempts` 추가 — C8), Outbox `requeue` 간선·`kit_events requeue` 자리. 입구 시험: M0.2 ② 입구 표의 Outbox·`JobRun`·`ImportJob`·`AiRun` 줄 전부. 데모 「수강생 가져오기 확정 두 번 동시 → 하나만, 확정 중 워커 죽임 → 임대 만료 뒤 다시 집어 한 번만 확정」 | Y01 |
| Y03 | 전이표 옮기기(ai·notify): `Proposal`·`RuleRun`·`Message` 전이표와 벡터, `ai/queue.py`·`ai/rules.py` 임대를 `claim`으로(`lease_until` → `locked_until` — C8), `notify` 취소·시각 변경·웹훅 재조회·지연 조회·대체 발송이 전이표로. #70의 임대 항목 닫음. 입구 시험: ② 입구 표의 `Proposal`·`RuleRun`·`Message` 줄 전부. 데모 「승인과 만료 스캔이 같은 제안을 동시에 → 하나만, `sending` 된 알림 취소 → 409」 | Y02 |
| Y04 | `PhoneNumber`: `core.phone`(`parse`·`formatted`·`masked`·`national`·`kind`·`InvalidPhone`)·`PhoneNumberField`·`spec/vectors/core/phone.json`, `format_phone` 지움, 시트 가져오기·내보내기·`notify.send`·`OptOut`·`recipient_for`·목록 필터가 `parse`(C6·C7), `kit_core.W201`. 입구 시험: ⑥ 입구 표의 지금 있는 입구 전부(마스킹·M10·K33은 그 티켓이). 데모 「엑셀에 `010-1111-2222, 010-3333-4444` 줄 → 줄 오류 `invalid_phone`, 수신 거부를 `010-1234-5678`로 걸고 `01012345678`로 보내도 발송 0」 | Y01 |
| Y05 | SSRF 관문: `core.outbound`(`fetch`·`Limits`·`trust`·`OUTBOUND.ALLOW`·`OutboundRefused`·`OutboundFailed(reached)`·`testing.FakeNetwork`)를 CIMD `SafeFetcher`에서 뽑아냄, `auth/outbound.py`·`auth/jwks.py`·`ai/providers.py`·`notify/solapi.py`의 `urllib` 전송을 `fetch`로(C5), 주소 판정 벡터, banned-api(`urllib.request`·`http.client`·`socket.*` 등)와 `check_clock.py` 동적 import 목록. 입구 시험: ③ 입구 표의 지금 있는 입구 다섯 각각 「사설 해석 → 거부·연결 0」. 데모 「CIMD `client_id`가 사설 주소로 풀리는 이름 → 등록 거부, 데모 settings에 사내 LLM `BASE_URL`(http, 허용 목록)이면 통과」 | Y01 |
| Y06 | 운영 설정: `core.ops`(`ops_setting`·형식·`OpsSettings`·`OpsSettingChange`·`ops_scope`·`update_ops_settings`)·미들웨어와 워커가 범위를 엶·`GET/PATCH /kit/ops/settings`·`kit_ops`·감사 신호(K04 `track`)·권한(`kit.settings.update`, 전역은 `system`). 입구 시험: HTTP·관리 명령 둘 다 같은 함수, 직접 갱신은 AST 검사가 잡음. 데모 「학원 원장이 예약 취소 마감을 24 → 12시간으로 → 다음 요청부터 취소 거부 기준이 바뀜, 200시간은 `invalid_args`, 이력·감사 1건, 한 요청 SELECT 1」 | Y01, K05 |
| Y07 | 이벤트 구독 멱등: `core.events`(`emit`·`@subscriber`·`EventEnvelope`·Outbox topic `core.event`·`ProcessedEvent`·보관 지우기 단계·`kit_events dead/requeue`), `spec/events.md` 11개의 `Signal.send`를 `emit`으로(동기 신호 그대로)·「구독 payload」 칸. 입구 시험: 배달 길 둘(첫 배달·임대 만료 재배달)과 `requeue` 모두 `(group, event_id)` 검사를 거침. 데모 「가져오기 확정(`sheets.import.committed`) → 구독 그룹 `demo.welcome_students`가 수강생마다 환영 알림 Outbox — 같은 봉투 재배달에도 알림 1통」 | Y02 |

### 6.3 Django — 2차

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| K25 | 저장소: `StorageBackend`(local·s3·fake)·`StoredFile`·임시 키 PUT → 한 번 읽기로 검증·불변 키 쓰기(선택 조건부 서버 복사 + 재확인)·서명 GET·`KitFileField`, 데모 수강생 첨부 파일 | K05 |
| K26 | 결제 공통·토스: `Gateway`(결제 결과 확인·`caps`)·`Payment`(미확정 상태·결속 검사)·환불 예약·판 번호 조건부 상태 저장(충돌 시 재조회)·웹훅(중복·역순, `eventId` 없는 웹훅은 매번 재조회·멱등 반영)·정기 재조회 작업, 데모 수강료 결제와 환불(사람 승인) — fake 토스와 문서 예시 고정본으로. 토스 테스트 키 샌드박스는 L01. `Payment` 전이표(M0.2 ②)·PG 호출은 관문(M0.2 ③). | K12, K04, K15, K19 |
| K27 | 결제 포트원·일할·정산: 포트원 V2 어댑터(`paymentId` 조회 검증, 수동 승인 `caps`, 문서 예시 고정본), `prorate` 벡터, `SettlementPeriod`·마감 작업·`fee_rule`, 데모 중도 환불(학원 정책은 `example/policies.py`)·월 정산 마감 | K26 |
| K28 | 문서 PDF: 템플릿·렌더링 경계(fetcher·시간·메모리)·연번·발행·해시, 데모 견적서·정산서 PDF(추출 텍스트·글꼴 검사) | K25, K27 |
| K29 | 전자서명(간이 — D2): 문서 판 결속 서명 요청·연락처 코드(시도 제한)·서명 방식 동의·서명·완료본 교부·`verify` 명령·감사 해시 사슬(K04 `HASH_CHAIN`), 데모 수강 계약서 서명(코드는 fake 채널로 받음) | K28, K14 |
| K30 | 개인정보 노출: `pii` 표시·마스킹(API·엑셀·감사·AI 입력)·`reveal`·`AccessLog`(다운로드 사유·K04 해시 사슬·보관 기간)·`access-review`, 데모 「수강생 전화는 마스킹, 원장만 원문 열람, 엑셀 내보내기에 사유·접속기록」 전화 마스킹은 `PhoneNumber`(M0.2 ⑥). | K17, K18, K04 |
| K31 | 개인정보 암호화·파기: `EncryptedField`·키 회전/재암호화/운영 제거/복구 키 보관/폐기·블라인드 인덱스·`rrn` 법적 근거·`RetentionPolicy`(딸린 데이터·`legal_hold`)·`PurgeLedger`(DB 밖)·`reapply-purges`, 데모 「수강 종료 3년 지난 수강생 파기 — 결제 기록은 법정 보관으로 남음, 파기 전 백업을 복원해도 재적용 뒤 다시 없음」 | K30, K15, K25 |
| K32 | 운영 템플릿: Dockerfile(`vendor/`만으로 설치)·compose(watchdog 포함)·`kit_check`·백업/복원(`restore-check.sh` 순서 강제)·`kit_watchdog`, 데모를 빈 VM에 올려 워커 정지 알림까지 | K24, K15, K25, K31 |
| K33 | 데모 공개(D5): `demo.sandcorp.co.kr`에 K32 묶음으로 배포. 완료 조건 — ① 가짜 데이터만: `DEMO_MODE=1`에서 `kit_check --demo`가 fake 아닌 어댑터·실 키·실 수신 번호가 하나라도 있으면 실패, 시드는 가상 이름·`010-0000-xxxx`·`example.com` 메일만, ② 초기화: 매일 04:00 KST에 DB·저장소를 시드 스냅숏으로 되돌리는 `global` 작업, 화면 머리띠에 다음 초기화 시각, ③ 악용 방지: 공용 체험 계정(역할별) 로그인만·가입·비밀번호 변경·OAuth 클라이언트 등록·CIMD 조회 끔(claude.ai 고정 클라이언트만 허용), IP당 쓰기 분당 30·업로드 1MB·하루 20개, 자유 입력 텍스트는 다른 방문자 화면에 노출 안 되게 세션별 임시 테넌트(2시간 만료, 시드 복제)로 분리, PDF 렌더링 분당 5, 발송·결제·AI는 fake라 외부 비용 0, `robots.txt` 차단·`noindex`, ④ 시험: 공개 주소에 대해 Playwright 시나리오 1·2·3·5·7 통과(시나리오 1은 공개 모드에서 「공용 관리자 체험 계정 로그인 → 역할이 관리자로 보임」으로 치환 — 소셜 로그인·역할 배정은 꺼져 있으므로 「소셜 로그인 버튼 없음·가입 거부」도 함께 확인), 쓰기 한도 초과 시 429, 다음 날 초기화 뒤 방문자 데이터 0 실 수신 번호 판정은 `PhoneNumber`(M0.2 ⑥). | K32, K31, K29, K23 |

### 6.4 Spring(Kotlin)

착수 조건(하나): Django 1차 묶음(K24)으로 실제 납품 1건이 나간 뒤. 각 티켓은 `spec/vectors/` 적합성 시험 통과 + `spring/example/`(같은 데모 백엔드, 같은 UI) 시나리오.

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| S01 | Gradle 다중 모듈·Spring Boot 스타터 뼈대·벡터 실행기·예제 앱·로컬 Maven 저장소 납품 묶음(POM·Gradle 모듈 메타데이터·잠금 파일) | K24 |
| S02 | core + audit + perm: 데모 「담당 강사가 자기 수업 예약 수정 → 감사 타임라인, 다른 강사는 거부 + 보안 기록」, 테넌트 우회 벡터 | S01 |
| S03 | auth(Spring Authorization Server·소셜 프리셋·자원 서버) | S02 |
| S04 | mcp(Spring AI MCP Server + 거르기·확인·감사) | S03 |
| S05 | notify + Outbox 워커 | S02 |
| S06 | sheets | S02 |
| S07 | ai 실행·승인 큐·규칙 | S04, S05 |
| S08 | 같은 UI로 예제 앱 화면 넷 E2E | S06, S07 |

2차 모듈의 Spring판과 Rust판은 의뢰가 올 때 해당 모듈 하나씩 티켓으로 낸다. S07의 주기 규칙은 jobs Spring판이 없으면 꺼 둔다(501).

### 6.5 실연동 (계정이 생긴 뒤 — D3)

외부 계정이 열리기 전에는 착수하지 않는다. K 티켓의 완료는 이 티켓들과 무관하다. 각 티켓은 「실계정으로 시험 → 응답을 녹화해 `spec/vectors/<모듈>/recorded/`의 문서 예시 고정본을 교체 → 교체한 고정본으로 CI 통과」가 완료 조건. 녹화는 저장 전에 비밀값을 고정 가짜 값으로 치환한다: API 키·`Authorization` 헤더·접근·리프레시·ID 토큰, 인가 코드·`state`·PKCE 값, PG `paymentKey`·빌링키·카드 번호 조각, 웹훅 서명·비밀, 전화번호(`010-0000-0001`…)·메일(`user1@example.com`…)·이름(가상 이름) — 같은 원본은 같은 가짜 값으로(응답 사이 참조 유지), 서명이 필요한 웹훅 녹화는 가짜 비밀로 다시 서명. `tools/check_recordings.py`(CI)가 토큰·키 형태·실제 전화번호 형태를 찾으면 실패.

| 티켓 | 조각 | 앞 티켓 · 선행 조건 |
|---|---|---|
| L01 | 결제 실연동: 토스페이먼츠·포트원 V2 테스트 키 샌드박스에서 결제 결과 확인·부분/전체 취소·웹훅 수신, 녹화 교체 | K27 · PG 테스트 계정 |
| L02 | 알림 실발송: 솔라피 발신번호 등록·알림톡 템플릿 심사 통과 뒤 SMS·LMS·알림톡 실발송, 실패 시 키트 대체 발송, 결과 웹훅, 녹화 교체 | K14 · 솔라피 계정·발신 프로필 |
| L03 | 소셜 실로그인: 카카오·네이버·구글 개발자 앱으로 첫 로그인·연결·해제, 녹화 교체 | K08 · 개발자 앱 셋 |
| L04 | LLM 실호출: anthropic·openai 키로 용도별 1회씩·사용량→비용 정산 대조·대체 모델, 녹화 교체, 월 한도 설정 | K18 · LLM 키 |
| L05 | claude.ai 커넥터 수동 시험: 공개 데모 주소에 claude.ai 커넥터를 연결해 authorize→token→`list_bookings` 1회 | K33 |

티켓 수: Django 33 + Spring 8 + 실연동 5 = **46**.

옛 번호 → 새 번호(초안 1 → 2): K01–K12 그대로 / K13+K14 → K13(합침) / K15 → K14 / K25 → K15(1차로 당김) / K16 → K16 / K17 → K17 / K18 → K18 / K19 → K19 / K20 → K20 / K21 → K21 / K22 → K22 / K23 → K23 / K32(납품 묶음) → K24 / K24 → K25 / K26 → K26 / K27 → K27 / K28 → K28 / K29 → K29 / K30 → K30·K31(나눔) / K31 → K32. 초안 3에서 K33·L01–L05 추가(번호 변화 없음).

## 7. 데모 앱·통합 시험

| 항목 | 내용 |
|---|---|
| 주제 | booking-settlement(학원): 수업·수강생·예약·결제·환불·월 정산·알림·AI 자동화 — 1·2차 모듈을 모두 지나는 유일한 주제 |
| 위치 | `django/example/`(백엔드) + `django/example/web/`(Next.js, `@sandcorp-kit/ui`) |
| 데이터 | 가상 학원 「한빛수학학원」 류 가상 이름, 번호 010-0000-xxxx, 2026-11 데이터. `manage.py demo_seed` |
| 외부 연동 | 기본 전부 fake(문서 예시 고정본·녹화 재생). CI·K 티켓 완료 판정은 외부 계정 없이 끝난다(D3). `DEMO_LIVE=1`(토스 테스트 키·솔라피 시험 발신·LLM 키)은 L01–L04가 끝난 뒤에만 쓴다 — 공개 데모(K33)에서는 켜지 않는다 |
| 공개 | `demo.sandcorp.co.kr`(D5, K33): 가짜 데이터만·매일 04:00 KST 초기화·방문자별 임시 테넌트·쓰기 한도·가입/클라이언트 등록 끔 |
| 타입 | 환경 변수 `KIT_THEME=t1-classic…t5-mobile` |

**통합 시나리오** (pytest E2E 1 + Playwright 1, CI에서 fake로)

1. 카카오(가짜) 첫 로그인 → 관리자 역할 배정 (공개 데모 `DEMO_MODE=1`에서는 공용 관리자 체험 계정 로그인으로 치환 — K33)
2. 엑셀로 수강생 20명 가져오기(오류 2줄 미리보기 → 고쳐서 다시) → 확정
3. 예약 생성 → 확정 메일·하루 전 알림톡 예약
4. 규칙 「신규 예약 분류」 자동 실행 → 목록에 AI 분류 배지
5. 문의 등록 → 답장 초안 제안 → 다른 직원이 웹 세션에서 초안 고쳐 승인(요청자 본인 승인은 거부) → 메일 발송 → 타임라인에 AI 초안 + 승인자
6. MCP 토큰(인가 서버 발급, `booking.read`만, `aud`=MCP 자원)으로 `list_bookings` 성공, `update_booking` 목록에 없음, 다른 자원용 토큰은 401
7. 결제(가짜 토스) → 중도 환불(사람 승인) 일할 계산 → 월 정산 마감 작업 → 정산서 PDF
8. 계약서 서명 요청 → 코드 확인·동의 → 서명 → 완료본 교부 → `kit_documents verify` 통과
9. 보관 기간 지난 수강생 파기 작업 → 딸린 AI 실행·메시지·첨부까지 파기, 결제 기록은 법정 보관으로 남음, 감사에 개인정보 없음
10. 다섯 타입으로 화면 넷 캡처 — M8 판정 기준(기준 이미지 차이 ≤ 0.5%·필수 요소·가로 스크롤 없음·겹침 0·콘솔 오류 0) 모두 통과

## 8. 버전·배포

| 항목 | 내용 |
|---|---|
| 판 번호 | SemVer, 언어별 태그: `django-vX.Y.Z`, `spring-vX.Y.Z`, `ui-vX.Y.Z`. 규약은 `spec-vN`(호환 깨질 때만 올림). 각 구현은 따르는 규약 판을 선언. 첫 납품 전까지 0.x. |
| 개발 중 설치 | Python: uv git 의존성(태그 고정, ssh — authkit과 같은 방식). Maven·npm: GitHub Packages(조직 비공개). |
| 납품 | **고객 저장소에 산출물을 넣는다.** `tools/kit-vendor`가 고객 저장소 `vendor/`에 넣는 것: Python 휠 + sdist(빌드 가능한 전체 소스), npm tgz(소스 포함), Spring은 **로컬 Maven 저장소 배치**(`vendor/maven/kr/co/sandcorp/kit/<모듈>/<판>/`에 jar·sources jar·POM·Gradle 모듈 메타데이터 `.module`·체크섬 — `flatDir`은 POM을 읽지 못해 전이 의존성을 잃으므로 쓰지 않는다), 그리고 빌드 가능한 키트 전체 소스 묶음(`vendor/src/sandcorp-kit-<판>.tar.gz`). 고객 저장소는 `pyproject`(`[tool.uv.sources]` path) + `uv.lock`, Gradle `maven { url = uri("vendor/maven") }` + 의존성 잠금(`gradle.lockfile`)·의존성 검증(`verification-metadata.xml` SHA-256), npm `file:` + `package-lock.json`으로 가리킨다. `vendor/SHA256SUMS`에 모든 파일 해시. 키트의 제3자 의존성(PyPI·Maven Central·npm 공개 패키지)은 공개 레지스트리에서 잠금 파일 해시로 받는다 — 고객 빌드는 샌드코프 저장소·레지스트리 없이 된다. 이것을 K24 완료 판정에서 시험한다: 깨끗한 컨테이너, 공개 레지스트리만 허용(샌드코프 GitHub·GitHub Packages·ssh 차단). 폐쇄망 고객에게는 `kit-vendor --with-deps`로 제3자 의존성까지 `vendor/wheelhouse/`·`vendor/npm-cache/`·`vendor/maven/`에 넣고(`uv sync --offline --find-links`, `npm ci --offline`, Gradle `--offline`), 네트워크 완전 차단에서 빌드·시험이 되는지 같은 티켓에서 확인한다. |
| 유지보수 | 납품마다 키트 판을 고정. 하자담보 기간에는 그 minor에 수정 판(patch)을 내 `vendor/`를 바꾸는 PR로 준다. |
| 변경 기록 | `CHANGELOG.md`(언어별), 마이그레이션 주의는 「올릴 때」 절. |
| 품질 문턱 | 태그 전 CI: 단위·벡터·데모 E2E·mypy strict·ruff·라이선스 검사(의존성 중 GPL/AGPL 없음). |

## 9. 라이선스·납품 계약 문구 초안

> ① (기존 범용 자산) 결과물 중 수급인이 계약 전부터 보유하거나 여러 고객에게 재사용하려고 독립적으로 개발한 범용 소프트웨어 구성요소로서, 납품 시 결과물의 `vendor/` 폴더에 수급인이 배포한 판 그대로 들어 있는 것(이하 「샌드코프 키트」라 하며, `sandcorp_kit`·`@sandcorp-kit`·`kr.co.sandcorp.kit` 패키지명, 판 번호와 `vendor/SHA256SUMS`로 식별한다)의 저작권과 그 밖의 권리는 수급인에게 남는다.
>
> ② (도급인 전용 결과물) 이 계약에 따라 도급인을 위하여 작성한 부분, 즉 도급인 전용 화면·업무 로직·데이터와 샌드코프 키트를 도급인용으로 확장하거나 고친 부분(`vendor/` 밖의 확장 코드와 `vendor/` 안 파일을 고친 차이분)의 권리는 대금을 모두 지급한 때 도급인에게 귀속된다. 다만 수급인은 그 차이분 중 도급인의 업무 고유 내용이나 영업비밀이 아닌 일반 결함 수정을 샌드코프 키트에 반영하여 비독점적으로 쓸 수 있다.
>
> ③ (사용권·소스 제공) 수급인은 도급인에게 샌드코프 키트를 기간의 제한 없이 추가 대가 없이 비독점적으로 사용·복제·수정할 수 있는 권리를 부여하고, 납품 시 빌드 가능한 샌드코프 키트 전체 소스를 결과물과 함께 제공한다. 도급인은 개발·운영·유지보수를 맡긴 제3자(수급인이 아닌 유지보수 업체를 포함한다)에게 샌드코프 키트를 사용·복제·수정하게 할 수 있다. 이 권리는 도급인이 결과물 또는 결과물을 포함한 사업을 양도할 때 양수인에게 함께 이전된다.
>
> ④ (제한) 도급인은 샌드코프 키트를 결과물과 분리하여 제3자에게 판매하거나 그 밖의 방법으로 재배포할 수 없다. 이 밖의 제한은 두지 않는다.
>
> ⑤ (독립 동작·하자담보) 결과물은 수급인의 서버나 서비스에 의존하지 않고 도급인의 서버에서 동작하며, 수급인은 하자담보 기간 동안 샌드코프 키트의 결함 수정본을 제공한다.

문구는 변호사 검토 전 초안이다. 견적서·계약서 본문의 「결과물의 권리는 도급인에게 귀속」 같은 일반 조항은 이 조항을 예외로 명시해야 충돌하지 않는다(「제○조에도 불구하고 샌드코프 키트는 제○조에 따른다」).

## 10. 결정

모두 결정됨(대표, 2026-12-01, 항목 77).

| # | 결정 | 결과 | 반영 위치 |
|---|---|---|---|
| D1 | 고객에게 주는 키트 권리의 폭 | 수정·양도 승계·소스 제공을 허용한다. 금지는 결과물과 분리한 재판매·재배포 하나. 고객 전용 변경분은 고객 소유, 고객이 맡긴 다른 유지보수 업체도 사용 가능. 크몽·위시켓 견적서에 「재사용 구성요소 포함, 사용권 제공」 한 줄을 늘 넣는다. | 9절 ③·④, 8절 납품 |
| D2 | 전자서명 수준 | 키트 간이 서명(연락처 통제 확인 코드 + 서명 방식 동의 + 해시 증적 — 실명 신원 확인 아님). 인증서 기반 서명·외부 전자계약 서비스 연동은 범위 밖 — 고객이 요구하면 별도 견적. | M10, K29 |
| D3 | 개발·시험용 외부 계정(토스페이먼츠·포트원, 솔라피, 카카오·네이버·구글 개발자 앱, LLM 키) | 나중에 만든다. 그때까지 모든 시험은 fake 어댑터나 문서 예시 고정본·녹화 재생으로 돌고, 어떤 K·S 티켓도 완료 판정에 실계정이 필요하지 않다. 실연동 시험은 계정이 생긴 뒤 L01–L05로 분리. 계정을 열 때 회사 명의, LLM은 월 한도를 건다. 실제 납품에서는 전부 고객 명의로 다시 연다. | 0절 원칙, M2·M6·M9 시험, K08·K14·K18·K26·K27, 6.5 |
| D4 | 알림 대행사 첫 연동 | 솔라피. NHN Cloud 등은 고객 요구 시. | M6, K14, L02 |
| D5 | 데모 공개 | booking-settlement 데모를 `demo.sandcorp.co.kr`(demo 하위 도메인)에 fake 연동 상태로 공개하고 크몽 포트폴리오 링크로 쓴다. 공개 조건(가짜 데이터·매일 초기화·악용 방지)은 K33 완료 조건. | 7절, K33, L05 |
| D7 | 코어 도메인 도구(2026-12-01) | 코어에 여섯 가지를 한 벌 둔다 — 도메인 오류 체계(갈래 여섯과 HTTP·MCP·워커 변환 한 곳), 상태 전이표(조건부 UPDATE·임대 포함), 안전한 외부 HTTP(SSRF 관문), 운영 설정 등록부, 이벤트 구독 멱등, `PhoneNumber` 값 객체. 기존 오류·상태 기계·외부 호출·전화번호 처리를 옮긴다. 넣지 않는 것: Repository 계층, 복식부기 원장, rate limit, 선언형 조건, plan-execute-undo. 사슬 C 뒤·Slot 사슬(D6) 앞. | M0.2, 6.2b Y01–Y07, M0·M2·M5·M6·M7·M9·M10·M12·M13, K26·K30·K33 |

## 11. 리뷰 반영 기록

### 리뷰 반영 기록 (1판)

적대적 리뷰 `codex-runs/20261201-144102/result.md`(판정 「고쳐서 다시」, 막힘 15·고칠 것 30·취향 2). 사실 지적은 공식 문서·sandcorp-auth·sandcorp-flow 코드로 확인했다. 확인처는 각 줄 끝 괄호.

**막힘**

| # | 지적 | 처리 |
|---|---|---|
| B1 | 납품물 고객 소유 ↔ 키트 권리 유보·제3자 허락 금지 충돌 | 반영 — 9절을 ①기존 자산 ②고객 전용 변경분(고객 소유) ③사용권(고객이 맡긴 다른 유지보수 업체 포함) ④제한 ⑤독립 동작으로 나눔, 일반 귀속 조항과의 예외 문구 안내. D1 갱신 |
| B2 | 테넌트를 먼저 잡힌 것으로 고름 | 반영 — M0 후보 전부 모아 불일치 400, 토큰 기준, 세션은 활성 멤버십 확인 |
| B3 | 외부 issuer에 `sub`만 | 반영 — M2 `FederatedSubject(iss, sub)`·`TRUSTED_ISSUERS`·`FederatedClient`, M1 클라이언트 주체 실효 스코프 |
| B4 | 매니저·Hibernate 필터로 격리 불충분 | 반영 — M0 base 매니저·`get_scoped`·벌크·raw·워커 문맥·교차 FK 규칙과 우회 시험, Spring `find()` 보완(Django는 정방향 FK에 `_base_manager`를 씀 — 공식 문서) |
| B5 | 자기 역할 스코프 수정으로 승격, owner 동시 강등 | 반영 — M1 위임 상한·자기 역할 편집 금지·전역 역할 수정 금지·owner 행 잠금 |
| B6 | 모델 쓰기 도구가 서비스 함수를 안 거침 | 반영 — M3 쓰기 경로 규칙, `ModelToolset` `write_fields`·`service` 필수 |
| B7 | confirm 토큰은 연속 실행을 못 막음 | 반영 — flow `confirm.py` 주석도 같은 한계를 적음. M3 재확인과 「사람 승인 필요 도구」(Proposal·웹 세션 승인) 분리, 2.3 관찰 문장 수정 |
| B8 | Proposal에 요청자 없음 | 반영 — M5 `requested_by_user`·`requested_via`·`rule_owner_user`·`executor_principal`, `user_id` 기준 자기 승인 판정 |
| B9 | 승인 경합·권한 회수·실행 장애 | 반영 — M5 「상태 전이」: 조건부 갱신·`version`·실행 직전 재검사·`execution_key` |
| B10 | Outbox 「커밋 후 쌓기」는 이벤트 유실 | 반영 — 같은 트랜잭션에 행, 전송만 커밋 뒤(M0·K13). 명세 M0 본문은 이미 「커밋과 함께」였고 K13 문구가 틀렸음 |
| B11 | 행 잠금·유일 제약이 외부 효과 1회를 보장 못 함 | 반영 — M0 「외부 효과」: 최소 한 번 + 임대 + 멱등 키 + `lookup` 재조회 + `unknown`, M12 임대 |
| B12 | 동시 환불·응답 유실 | 반영 — M9 「환불」 가능액 예약·멱등 키·`unknown` 재조회 |
| B13 | 필드 읽기 권한을 privacy에 맡김 | 반영 — M0 「필드 공개」(허용 목록·`read_scope`·`secret`)를 기본 기능으로, M1 범위 밖·M13 문구 수정 |
| B14 | complete 뒤 PUT 덮어쓰기 | 반영 — M11 임시 키 → 검증 → 불변 키 서버 복사, 불변 키 PUT 서명 금지 |
| B15 | 주민번호를 설정만으로 허용 | 반영 — M13 `legal_basis` 필수, 없으면 기동 실패(개인정보 보호법 제24조의2① 확인) |

**고칠 것**

| # | 지적 | 처리 |
|---|---|---|
| F1 | Django 6.x × PG14·MySQL 8 | 반영 — 3절 지원 행렬·CI 조합(6.1은 PG 15+·MySQL 8.4+, 6.0은 PG 14+ — Django 공식 DB 지원표) |
| F2 | 네이버를 OIDC처럼 취급 | 반영 — `ProviderCaps`, 네이버는 OAuth 2.0 + `/v1/nid/me`(naver-openapi-guide 로그인 API 문서에 ID 토큰·nonce·PKCE 없음 확인, 개발자 사이트는 자동 조회 차단) |
| F3 | OIDC인데 EdDSA만, ID 토큰 계약 없음 | 반영 — ID 토큰 RS256 필수(OIDC Core 15.1)·필수 클레임·nonce·`openid` 조건·`typ` 구분. sandcorp-auth는 ID 토큰도 EdDSA라 그대로 이식하지 않음 |
| F4 | `resource`↔`aud` 결속 시험 없음 | 반영 — M2 「resource 결속」·벡터, M3 `aud` 검사(MCP 인가 규격 2025-11-25: 양쪽 요청에 `resource` MUST) |
| F5 | Streamable HTTP 불완전 | 반영 — M3 전송: 202·GET/DELETE 405·Origin 403·판 헤더(없으면 2025-03-26, 틀리면 400)·initialize 협상(전송·생명주기 규격 확인, flow `views.py`가 이미 같은 동작) |
| F6 | 유출 키·동의 철회·멤버십 정지 시 토큰 | 반영 — M2 「회수」: `RevokedGrant`·`kit_keys revoke`·JWKS 캐시 무효화·최대 유예 10분, 동시 리프레시 시험 |
| F7 | 토큰·OTP·개인키·암호화 키 저장 기준 | 반영 — M2 「비밀 저장」(sandcorp-auth `code_hash`·`token_hash`·`private_key_encrypted` 방식), M13 재암호화·폐기·인덱스 재계산 |
| F8 | CIMD SSRF | 반영 — M2 「CIMD 조회」 fetcher 규칙(MCP 보안 지침: 리다이렉트 단계별 검사·IPv6·링크 로컬·DNS 고정). 크기·시간 제한은 지침에 없어 키트가 정함 |
| F9 | 로그아웃·재설정·재인증·CSRF | 반영 — M2 「세션 경계」 |
| F10 | 포트원 V2는 토스식 승인과 다름 | 반영 — M9 `complete` = 결제 결과 확인, 포트원은 `GET /payments/{paymentId}` 검증, 수동 승인은 `caps.manual_confirm`(포트원 연동·수동 승인 문서 확인) |
| F11 | 미확정 상태·웹훅 중복/역순 | 반영 — M9 상태 `pending`·`unknown`·`waiting_deposit`, 결속 검사, 재조회만 신뢰, 10분 재조회, 결제수단 확정(포트원 문서: 웹훅 순서 미보장·재조회 권장) |
| F12 | 알림톡 광고 | 반영 — M6 「채널별 정책」 알림톡은 info만, ad 템플릿 저장 거부(카카오 심사 가이드: 일부라도 광고면 발송 불가) |
| F13 | 솔라피 자체 대체 발송과 겹침 | 반영 — 키트 한 곳 책임, `disableSms=true`(솔라피 기본 false 확인), 접수/전달 구분, 발신번호·LMS·예약 취소/변경 시험. 대행사 예약 발송은 쓰지 않음 |
| F14 | AI 월 한도 초과 가능 | 반영 — M5 「비용」 예약·정산·대체 모델·월 경계 |
| F15 | 가져오기 미리보기 뒤 변경·동시 upsert | 반영 — M7 확정 재검증·잠금·유일 제약, `save_row` 서비스 필수(모델 직접 저장 기본값 삭제) |
| F16 | CSV/xlsx 수식·업로드 자원 | 반영 — M7 「수식 방지」·「자원 제한」·오류 파일 권한·보관 |
| F17 | 롤백 시 거부 기록 소실 | 반영 — M4 「두 저장 경로」(보안 기록은 별도 연결), M1 시험 수정 |
| F18 | 접속기록 요건 | 반영 — M13 「접속기록」 항목·다운로드 사유·1년/2년·위변조 방지. 점검 주기는 2025-10 개정으로 내부관리계획 사항(2차 자료로 확인, 고시 원문은 자동 조회 실패 → 납품 전 재확인 표시) |
| F19 | 파기 범위가 원본 행뿐 | 반영 — M13 `subject_links`로 AI 출력·알림 본문·가져오기 파일·첨부·문서, `legal_hold` 분리, 백업 한계와 `reapply-purges` |
| F20 | 코드 확인 ≠ 신원, 해시 ≠ 서명 의사 | 반영 — M10 시도 제한·문서 판 결속·서명 방식 동의·완료본 교부·`verify`, 「연락처 통제 확인」으로 명칭 정정, D2 갱신(전자서명법 제3조 원문은 자동 조회 실패 — 효력 주장은 넣지 않음) |
| F21 | PDF 렌더러가 내부망·로컬 파일 읽음 | 반영 — M10 「렌더링 경계」 허용 fetcher·30초·512MB(WeasyPrint 보안 문서 확인) |
| F22 | 감시가 워커 안에서 돎 | 반영 — M14 별도 `watchdog` 서비스/systemd 타이머, Outbox 비경유 직접 알림, 10분 이내 시험 |
| F23 | `flatDir`은 전이 의존성 손실 | 반영 — 8절 로컬 Maven 저장소(POM·`.module`)·잠금·검증 메타데이터·전체 소스(Gradle 문서: flatDir은 POM 미지원) |
| F24 | 목록 page ↔ MCP cursor | 반영 — M0 안정 정렬(`id` 꼬리)·MCP keyset cursor 변환·동시 변경 시 기준 |
| F25 | jobs 필수 의존 누락 | 반영 — 5절 그래프·표에 「기능별 필수」 열, 미설치 시 501 `feature_unavailable`·점검 오류 |
| F26 | K19→Rule, K25→K15 간선 | 반영 — `Proposal.rule` nullable(K19가 FK 추가), jobs 티켓(새 K15)이 K14 뒤 |
| F27 | 묶음이 운영 템플릿 뒤, Spring 착수 조건 둘 | 반영 — 납품 묶음을 1차 끝 K24로 당기고 운영 템플릿 K32가 그 뒤, Spring 착수 조건을 「K24로 납품 1건」 하나로, S01 → K24 |
| F28 | 사용자 시나리오 없는 티켓 | 반영 — Outbox는 메일과 합쳐 K13(예약 메일 재처리), 개인정보는 K30(마스킹·접속기록)·K31(만료 수강생 파기)로 나눔, S02에 담당자 수정·감사 시나리오 |
| F29 | 「깨짐 0」「같은 내용」 판정 기준 없음 | 반영 — M8 기준 이미지·0.5%·필수 요소·가로 스크롤·겹침·콘솔, M10 추출 텍스트·글꼴 내장·쪽 수, 7절 시나리오 10 |
| F30 | 벡터·오류 좌표·알림 기한 미정 | 반영 — M3 `spec/vectors/mcp/2025-11-25` 입력·기대, M7 오류 좌표 집합 일치(행·열 정의), M14 10분 이내 |

**취향**

| # | 지적 | 처리 |
|---|---|---|
| T1 | Ninja·DRF 둘 다 첫 판 | 반영 — 첫 판 ninja만, DRF는 수요 생길 때 |
| T2 | 회차 환불·10원 내림·수수료는 업종 정책 | 일부 반영 — `rounding` 필수 인자·`fee_rule` 기본 0·환불 정책 확장 지점, 학원 정책은 `example/policies.py`. 반박: `prorate`(기간·회차 기준 계산) 자체는 구독·수강·대여 업종 공통이라 키트에 남긴다 |

**티켓 변화**: 수 40 그대로(Django 32 + Spring 8). 옛 K13+K14 합침, 옛 K30 둘로 나눔, 옛 K25(jobs) 1차 K15로 당김, 옛 K32(묶음) K24로 당김. 내용·번호·앞 티켓이 바뀐 티켓 33(K06·S03–S08 외 전부).

### 리뷰 반영 기록 (2판)

리뷰: `codex-runs/20261201-145836`(막힘 4, 고칠 것 6, 취향 3). 전부 반영, 반박 0.

| # | 지적 | 처리 |
|---|---|---|
| B1 | 숨긴 필드를 검색·필터·정렬로 추론 | 반영 — M0 필드 공개를 `q`·필터·정렬·집계·관계 경로까지 넓힘. 읽을 수 없는 필드는 검색 대상에서 빠지고 필터·정렬은 모르는 필드와 같은 400 `invalid_filter`. MCP 인자·엑셀·AI 검색도 같은 `ListSpec` 검사. HTTP·MCP 추론 벡터 추가(K03) |
| B2 | MCP·수동 제안의 실행 권한 미정 | 반영 — M5 「실행 권한」 행: 근원(규칙은 소유자, mcp·수동은 요청자 `requested_scopes` ∩ 현재 역할)과 승인자 모두 `check(action.scope, target)` 통과, 객체 규칙은 근원 사용자로 판정, 근원 비활성이면 실행 안 함. `Proposal.requested_scopes` 추가, 권한 상승 시험(K19) |
| B3 | 검증과 복사 사이 업로드 교체 | 반영 — M11: 임시 키를 한 번 스트리밍으로 읽으며 해시와 불변 키 쓰기를 동시에(경합 창 없음). 선택 `STORAGE_SERVER_COPY`는 고정 VersionId 또는 `x-amz-copy-source-if-match` 조건부 CopyObject 뒤 재해시(S3 CopyObject 문서로 확인). 경합 시험(K25) |
| B4 | 복원 뒤 파기 재적용 정보 없음 | 반영 — M13 `PurgeLedger`를 DB 밖 `_purge-ledger/<날짜>.jsonl`에 파기 커밋 전에 기록, 복원 뒤 `PURGE_REPLAY_PENDING`이면 `/readyz` 503, `kit_privacy reapply-purges`로 해제. M14 `restore-check.sh`가 순서 강제(K31·K32) |
| F1 | `_base_manager` 거름은 Django 주의사항과 충돌 | 반영(Django 문서 「Base managers」로 확인 — 행을 거르지 말 것, 정방향 FK 접근에 쓰임) — base 매니저는 거르지 않고 「교차 테넌트 FK가 생기지 않는다」를 경계로: `scoped_update`·`scoped_bulk_*`·`get_scoped`, `raw()`·`extra()`·`RawSQL` 금지, AST 검사기 + 시스템 점검, 워커는 `with_tenant`, PostgreSQL 선택 복합 FK. 교차 FK 시험(K02) |
| F2 | 회수·발급 같은 시각이면 회수 안 됨 | 반영 — 시각 비교를 버리고 `GrantVersion` 번호 + 토큰 `gv` 클레임, 발급·회수를 `FOR UPDATE`로 직렬화. FixedClock 같은 초 시험·동시 시험(K10, 실제 PostgreSQL 3라운드×12스레드=36회·MySQL 1라운드×12회 — #67-7) |
| F3 | 옛 키 폐기가 백업을 무시 | 반영 — `retire`는 키를 `KIT_RECOVERY_KEYS`로 옮기고 `destroy <kid>`는 백업 보관 기간이 지난 뒤에만. 백업은 재암호화하지 않음, 복원 절차 명시. 복구 키·장부는 백업과 따로 보관(K31·K32) |
| F4 | `JobRun`에 테넌트 실행 단위 없음 | 반영 — `periodic(scope="tenant" 또는 "global")`, `JobRun.tenant`·`parent`, 테넌트별 하위 실행, 유일 `(key, tenant, scheduled_for)` + tenant null 부분 유일 색인, 멱등 키 `job:<key>:<tenant>:<scheduled_for>`(K15) |
| F5 | MCP 2025-03-26은 배치 수신 필수 | 반영(MCP 2025-03-26 Transports 「MUST support receiving batches」, 2025-06-18부터 배치 제거로 확인) — 판 헤더 없음·2025-03-26이면 배치 처리, 2025-06-18·2025-11-25이면 400, 배치 안 `initialize`는 400(K11) |
| F6 | 오프라인 납품 시험과 납품 내용 불일치 | 반영 — 기본 묶음은 「공개 레지스트리만 허용, 샌드코프 저장소·레지스트리 차단」 깨끗한 환경 시험으로 바로잡고, 폐쇄망용 `kit-vendor --with-deps`(휠하우스·npm 캐시·Maven) + 완전 차단 시험을 따로 둠(8절, K24) |
| T1 | Ruff 사용자 규칙 불가 | 반영(Ruff 문서 FAQ로 확인 — 사용자·외부 플러그인 규칙 미지원) — `tools/check_tenancy.py` AST 검사기(CI·pre-commit) + Django 시스템 점검 |
| T2 | K18·K30 의존 간선 | 반영 — K18 앞에 K13(워커) 추가. `HASH_CHAIN`과 끊김 검사 명령을 K04로 옮겨 K29·K30은 K04를 쓴다(K30 → K29 간선 불필요) |
| T3 | SMS EUC-KR 바이트 벡터 | 반영(솔라피 문서로 확인 — EUC-KR 기준, 한글 2바이트) — M6 길이 계산·LMS 2,000바이트·인코딩 불가 문자 거부, `spec/vectors/notify/sms-length.json`(한글 45/46자, 영문 90/91자, 이모지, 2,001바이트)(K14) |
| 결정 | 대표 결정 D1–D5(2026-12-01, 항목 77) | 반영 — 10절을 결정표로 바꿈. D1 → 9절 ③(소스 제공 명시·제3자 용도 제한 삭제)·④(금지는 분리 재판매·재배포 하나). D2 → M10 범위 밖·K29. D3 → 0절 원칙, M2·M6·M9 시험을 문서 예시 고정본으로, K08·K14·K18·K26·K27 완료 조건에서 실계정 제거, 6.5 L01–L05 신설. D4 → K14·L02. D5 → 7절 「공개」 행, K33 신설(가짜 데이터·매일 초기화·악용 방지·공개 주소 E2E) |

**티켓 변화**: 40 → 46(Django 33 + Spring 8 + 실연동 5). 새 티켓 K33(데모 공개)·L01–L05(실연동, 계정 생긴 뒤). 기존 번호는 그대로. 내용이 바뀐 티켓 18개: K02·K03·K04·K08·K10·K11·K14·K15·K18·K19·K24·K25·K26·K27·K29·K30·K31·K32. 앞 티켓이 바뀐 것: K18(+K13). 실계정 없이는 판정할 수 없는 K·S 완료 조건 0.

### 리뷰 반영 기록 (3판)

리뷰: `codex-runs/20261201-151026`(막힘 0, 고칠 것 4, 취향 3). 전부 반영, 반박 0.

| # | 지적 | 처리 |
|---|---|---|
| F1 | 알림 결과 웹훅의 신뢰 경계 없음 | 반영(솔라피 웹훅 문서로 확인 — `X-Solapi-Signature: t=…,v1=…`, `HMAC-SHA256(hex(SHA1(secret)), "<t>.<원본 본문>")`, 300초 창, 옛 `X-Solapi-Secret`은 위변조·재전송을 못 막아 신규 사용 비권장, 본문은 이벤트 배열이고 배달 id 없음) — M6 「결과 웹훅」 행: 서명·시각 검사, 엔드포인트별 테넌트·계정·비밀 결속, `messageId` 결속, 본문은 신호일 뿐 상태·대체 발송은 `status` 조회로만, 중복 재조회 1회·대체 `fallback_of` 1회. 위조 시 대체 발송 0건 벡터(K14) |
| F2 | MySQL에 부분 유일 인덱스 없음 | 반영(Django 6.0 문서로 확인 — `Index.condition`은 MySQL·MariaDB에서 무시, `UniqueConstraint.condition`도 같은 제한) — M12 `JobRun.run_slot`(NOT NULL, `t:<id>`·`*`) + 조건 없는 유일 `(key, run_slot, scheduled_for)`. PostgreSQL·MySQL 8.4 실제 DB 동시 생성 시험(K15) |
| F3 | auto 규칙의 승인자 없는 전이·권한 모순 | 반영 — M5 「auto 경로」 행: 자격(rule·auto·`approval="human"` 아님), `status=approved`·`decision_kind=auto`로 같은 조건부 전이, 승인자 검사 대신 자동 자격 재확인(`auto_revoked`). mcp·manual·`approval="human"`은 언제나 사람 승인. auto 시험과 사람 승인 강제 시험을 나눔(K20) |
| F4 | PG 재조회만으로 동시 갱신 순서 보장 안 됨 | 반영 — M9: 웹훅·결과 확인·수동 승인·환불 응답·정기 재조회 다섯 경로 모두 PG 호출 전 읽은 `version`으로 조건부 `UPDATE`, 충돌 시 재조회 후 재시도(3회), `Refund`도 같음. 장벽 끼워 넣기 시험(paid 저장이 cancelled를 되돌리지 못함)(K26) |
| T1 | 스코프 부족 토큰으로 제안 생성 기대(입구 거부와 모순) | 반영 — M5 시험: `booking.read` 토큰은 목록에 없고 호출 거부(제안 0), 실행 직전 권한 축소는 필요한 스코프로 만든 제안 뒤 요청자 스코프 회수로 |
| T2 | K32가 K31 명령을 씀 | 반영 — K32 앞 티켓에 K31 추가(순환 없음: K31은 K30·K15·K25) |
| T3 | 녹화 비밀값 제거 기준 | 반영 — 6.5: 토큰·인가 코드·`state`·PKCE·`paymentKey`·서명·비밀·연락처·이름을 일관된 고정 가짜 값으로 치환, 웹훅은 가짜 비밀로 재서명, `tools/check_recordings.py` CI 검사 |

**티켓 변화**: 수 46 그대로. 내용이 바뀐 티켓 5개: K14·K15·K20·K26·K32(앞 티켓 +K31). 6.5 공통 완료 조건(녹화 치환)으로 L01–L04도 영향.

### 리뷰 반영 기록 (4판)

리뷰: `codex-runs/20261201-151656`(판정 「통과」, 막힘 0, 고칠 것 2, 취향 2). 전부 반영, 반박 0. 이 판으로 명세 확정.

| # | 지적 | 처리 |
|---|---|---|
| F1 | 웹훅 누락 복구가 jobs에 기대는데 notify는 jobs 비의존, K15가 K14 뒤 | 반영 — jobs를 당기지 않고 M6 ⑤를 코어 Outbox 지연 상태 조회(10분~24시간 간격 늘림, 미확정이면 `unknown`·운영 알림)로 바꿈. 5절 「notify: core」 의존과 K14(K13 뒤) 순서가 그대로 맞음. jobs 미설치 상태 복구 시험 추가(K14) |
| F2 | 토스 `PAYMENT_STATUS_CHANGED`에 `eventId` 없음, 전송 id는 매번 바뀜 | 반영(토스 웹훅 이벤트 문서로 확인 — 「`PAYMENT_STATUS_CHANGED`처럼 본문에 `eventId`가 없는 웹훅도 있습니다」, `tosspayments-webhook-transmission-id`는 「보낼 때마다 새로 발급되므로 중복 처리에 쓰지 마세요」, `eventId`는 재전송에도 같은 값) — M9: 안정 id가 있으면 id로 중복 제거, 없으면 매번 재조회하되 변화 없으면 판·이벤트 그대로(멱등 반영), 상태 이벤트는 (payment, 상태, version) 유일. `last_event_at`으로 재조회를 생략하던 문구 삭제. 전송 id만 바꾼 3회 수신 시험(K26) |
| T1 | `ImportJob.status`에 `committing` 없음 | 반영 — M7 열거형에 `committing`(임대 만료 시 `validated`로 되돌림) 추가, K17에 열거형·전이표 일치 명시 |
| T2 | 공개 데모는 공용 계정만인데 시나리오 1이 소셜 첫 로그인 | 반영 — 7절 시나리오 1에 공개 모드 치환(공용 관리자 체험 계정 로그인) 명시, K33 ④에 치환과 「소셜 로그인 버튼 없음·가입 거부」 확인 추가 |

**티켓 변화**: 수 46 그대로. 내용이 바뀐 티켓 4개: K14·K17·K26·K33. 앞 티켓 변화 없음.
