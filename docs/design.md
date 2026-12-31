# sandcorp-kit 설계 명세

- 저장소: `sandcorporation/sandcorp-kit` (비공개)
- 판: **확정** (2026-12-01, 적대적 리뷰 1·2·3·4판(4판 「통과」)과 대표 결정 D1–D5(항목 77) 반영 — 끝 절 「리뷰 반영 기록」). M0.1·6.2a(D6)는 **확정**(적대 리뷰 마침, #72). M0.2·6.2b(D7)는 **적대 리뷰 3판 반영, 확정**(1판·재리뷰 2판·3판 — 6판·7판·8판 기록, 범위는 대장 지시대로 줄인 그대로)
- 범위: 핵심 3 + 1차 5 + 2차 7 + 바탕 1 = 모듈 16
- 구현 순서: Django → Spring(Kotlin) → Rust(의뢰 올 때)

## 0. 원칙

| 원칙 | 내용 |
|---|---|
| 고객 서버 안에서 돈다 | 키트는 고객 저장소에 들어가는 라이브러리. 샌드코프 서버·계정·키에 실행 중 의존하지 않는다(빌드 때도 — 9절 납품 묶음). |
| 외부 서비스는 고객 명의 | LLM 키·PG 상점·알림톡 발신 프로필·S3 버킷은 고객 계정. 키트는 어댑터만. |
| 규약이 정본 | `spec/`의 데이터 모델·인터페이스·이벤트·오류 형식이 정본. 언어 구현은 `spec/vectors/`의 적합성 시험을 통과해야 한다. |
| 단일 테넌트가 기본 | 외주 대부분은 회사 하나. `tenancy = single`이면 기본 테넌트가 자동으로 있고 모든 API가 그대로 돈다. 다중 테넌트는 설정 하나로 켠다. |
| 모듈은 켜고 끈다 | 필요한 앱만 `INSTALLED_APPS`에 넣는다. 무거운 의존성(openpyxl·WeasyPrint·boto3·LLM SDK)은 extras. |
| 외부 연동마다 가짜 | 모든 어댑터에 `fake` 구현 — 바깥 구현은 M0.1 Slot 뒤에 두고 Slot마다 fake를 선언한다. 시험·데모는 외부 계정 없이 돈다(대표 결정 D3). HTTP 어댑터 시험은 공식 문서 예시로 만든 응답 고정본을 가짜 HTTP 서버로 재생한다. 실계정이 필요한 시험(실발송·실결제 샌드박스·실소셜 로그인·실 LLM 호출)은 K 티켓의 완료 조건에 넣지 않고, 계정이 생긴 뒤의 실연동 티켓(L01–L05)으로 분리한다. |
| 시각·난수 주입 | `Clock`·`Ids`를 주입받는다(원본 키트 방식). 시험은 `FixedClock`. |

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

### 2.1 인증 클라이언트 키트 — 이하 원본 키트 (사내 인증 서버 저장소의 파이썬 클라이언트)

| 모듈 | 가져다 쓸 것 | 다른 점 |
|---|---|---|
| `tokens` | JWT 검증 순서(T1–T10 → 훅 → 스코프), `JwksCache`(TTL·재조회 간격·실패 시 옛 키 유지), `Clock` 주입, `TokenRejected`/`InsufficientScope` 구분 | 원본 키트은 issuer가 사내 인증 서버 하나이고 `acct`·`amr: fed`·`owner_only`처럼 샌드코프 계정 체계를 안다. 키트는 issuer·계정 규칙을 설정으로 받는다. |
| `resource` | RFC 9728 메타데이터·경로 계산·`WWW-Authenticate` 문자열 | 그대로 이식 |
| `django` | `BearerConfig`(값 또는 인자 없는 함수), `require_bearer`, ninja `BearerAuth`, 401/403/503 응답 표 | 키트는 bearer 결과를 `Principal`(코어)로 바꿔 perm에 넘긴다. |
| `login` | PKCE·state·nonce·600초 만료·`SessionAttemptStore`·`exchange_code`·`verify_id_token` | 원본 키트은 사내 인증 서버만 상대. 키트는 제공자마다 기능을 선언한다(`ProviderCaps(oidc, pkce, nonce)`) — 구글: OIDC(PKCE·nonce·ID 토큰 RS256 검증), 카카오: OAuth 2.0 + 사용자 API(PKCE), 네이버: OAuth 2.0 접근 토큰 + 프로필 API `/v1/nid/me`(state만, ID 토큰·nonce·PKCE 없음). 사내 인증 서버 소셜 제공자 서비스의 구글/카카오 분리 방식을 따른다. |
| `testing` | `FixedClock`, `SigningKey`, `FakeJwks`, `FakeTokenEndpoint` | 키트 `testing`의 바탕. 가짜 카카오·네이버·구글을 더한다. |

**의존하지 않고 이식한다.** 원본 키트은 Python 3.14 전용이고 비공개 사내 인증 서버 저장소의 git 의존성이라, 고객 납품물이 그 저장소를 볼 수 없다. 코드를 키트로 옮기고(같은 소유, 출처 주석) 키트 하한(3.12)에 맞춘다. 원칙 「설정은 함수 인자로만」은 저수준 함수에 남기고, Django 앱 층은 `SANDCORP_KIT` 설정 하나를 읽는다.

### 2.2 사내 인증 서버 (OAuth 앱, authlib 1.9)

| 가져다 쓸 것 | 키트에서 |
|---|---|
| `Resource`·`Scope`·`Client`·`Consent`·`AuthorizationCode`·`RefreshTokenFamily`·`SigningKey`·`WebhookDelivery` 모델 | `kit_auth` 인가 서버 모델의 원형. `Resource`는 고객 서버 하나면 기본 1개. |
| 리프레시 토큰 패밀리(재사용 감지 시 패밀리 폐기) | 그대로 |
| CIMD 클라이언트(claude.ai `oauth/mcp-oauth-client-metadata`) | MCP 커넥터 연결용으로 그대로 |
| 외부 신원 규칙(제공자 `sub` 정의, 자동 병합 없음, 마지막 신원 해제 금지, 같은 이메일 경고) | `ExternalIdentity` 규칙 그대로. 제공자는 google·kakao·**naver**(github 대신 기본). |
| 웹훅 대기열·HMAC 서명·8회 재시도 | 코어 `Outbox` 재시도 규칙의 원형 |
| 대표/일반 사용자, TOTP, 약관 동의, 탈퇴 | 가져오지 않는다(샌드코프 고유). 약관 동의·탈퇴는 privacy 확장 지점으로만. |

### 2.3 사내 업무 앱의 MCP

| 파일 | 구조 | 키트에서 |
|---|---|---|
| `protocol.py` | `initialize`·`ping`·`tools/list`·`tools/call`, JSON-RPC 오류는 200+`error`, 도구 실패는 `result.isError` | `kit_mcp.protocol` |
| `registry.py` | `register(args 모델)` 데코레이터, `ToolContext`, `ToolError(code, message)`, 도구 주석 | `@tool` + `ModelToolset` |
| `access.py` | 테넌트 인자 → 멤버십 해석 → 도구 권한 | perm 위임으로 일반화 |
| `confirm.py` | 2단계 `confirm_token`: (도구·테넌트·sub·인자 해시)에 묶인 서명, TTL 300초, 1회 사용, 사용 기록 정리 | 그대로 일반화 |
| `audit.py`·`models.McpAuditEvent`·`prune_mcp_audit` | 호출 감사·보관 정리 | `kit_audit`에 합친다(출처 `mcp`) |

사내 업무 앱 운영에서 나온 관찰을 규약에 반영: 자기 요청 승인 금지(self_approval), 사설 IP URL 거부, 빈 문자열과 null 구분, 클라이언트가 쓰기 도구를 승인 없이 연속 실행함 → 2단계 토큰으로는 막지 못하므로(사내 업무 앱 `confirm.py`도 「사람이 확인했는지 알 수 없다」고 적음) 되돌리기 어려운 도구는 M3 「사람 승인 필요 도구」로 승인 큐를 거친다.

### 2.4 데모 시안 (시안 묶음의 BRIEF)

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
| M0 | 코어(테넌트·주체·목록·대기열·확장 M0.1) | `sandcorp_kit.core` (`kit_core`) | 바탕 | — |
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
| M15 | 상품·옵션·주문 | `sandcorp_kit.commerce` (`kit_commerce`, 앱 이름은 조율자 추정) | 2차 | — |
| M16 | 문의함 | `sandcorp_kit.inquiry` (`kit_inquiry`, 앱 이름은 대장 추정 — 다른 앱 `kit_<모듈>` 꼴) | 2차 | `[privacy]` cryptography(봉인), 접수 알림·답장은 `[notify]` |
| M17 | 사용량·한도 | `sandcorp_kit.usage` (`kit_usage`, 앱 이름은 작업자 추정) | 2차 | `[usage]` httpx(어댑터만) |
| M18 | Slack 연결·카드 | `sandcorp_kit.slack` (`kit_slack`, 앱 이름은 작업자 추정 — 다른 앱 `kit_<모듈>` 꼴) | 2차 | `[slack]` httpx(어댑터만) |
| M19 | 메일함 연결 | `sandcorp_kit.mailbox` (`kit_mailbox`, 앱 이름은 작업자 추정 — 다른 앱 `kit_<모듈>` 꼴) | 2차 | `[mailbox]` httpx(어댑터만) |

공통 Django 하한: Python ≥ 3.12. 지원 행렬(Django 공식 DB 지원표 기준, 단 PostgreSQL 은 키트가 **15 부터**만 지원한다 — 14 는 커뮤니티 지원이 끝났고 CI 에서도 뺐다, 0.7.8)과 CI 조합:

| Django | PostgreSQL | MySQL | MariaDB | CI 조합 |
|---|---|---|---|---|
| 5.2 LTS | 15+ | 8.0.11+ | 10.5+ | Py 3.12 × PG 15, Py 3.13 × MySQL 8.0 |
| 6.0 | 15+ | 8.0.11+ | 10.6+ | Py 3.13 × PG 16 |
| 6.1 | 15+ | 8.4+ | 10.11+ | Py 3.14 × PG 17, Py 3.14 × MySQL 8.4 |

PostgreSQL 우선, SQLite는 단위 시험만(`SKIP LOCKED`·잠금 시험은 PG에서 — 단 M0.2 전이 경합 시험(두 연결 같은 행 → 하나만)은 PostgreSQL·MySQL 두 백엔드에서 돈다). MariaDB는 지원표에만 있고 CI는 고객 요구 시 더한다. API 층은 django-ninja(원본 키트·사내 업무 앱과 같음) 하나만 둔다 — HTTP 가 있는 모듈마다 `<모듈>.http` 가 `router` 공장을 내고(extra `ninja`), 앱은 자기 `NinjaAPI` 에 `install(api)` 와 `add_router` 로 붙인다(spec/modules/core.md 「HTTP(django-ninja)」, #302). DRF 어댑터는 DRF를 쓰는 고객 납품이 생길 때 더한다 — 핵심 로직은 프레임워크 중립 서비스 함수라 어댑터만 늘면 된다.

설정은 하나:

```python
SANDCORP_KIT = {
    "TENANCY": "single",            # single | multi
    "CLOCK": "sandcorp_kit.core.clock.SystemClock",
    "AUTH": {...}, "AI": {...}, "NOTIFY": {...}, ...
    "SLOTS": {...}, "ADAPTERS": {...}, "DEMO_MODE": False, "ALLOW_FAKE": False, "TESTING": False,   # M0.1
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
| 오류 형식 | `{"error": "<code>", "message": "<사람용>", "fields": {"<필드>": ["<code>"]}}`. 401/403은 원본 키트 표 그대로. 선택 모듈이 없어 못 하는 기능은 501 `feature_unavailable`(`{"module": "<이름>"}`). 예외 갈래(`Rejected`·`NotFound`·`Conflict`·`NotPermitted`·`NeedsHuman`·`Transient`)와 HTTP·MCP·워커 변환은 M0.2 ①. |
| `Outbox` | `id`, `tenant`, `topic`, `payload`, `idempotency_key`, `due_at`, `attempts`, `max_attempts`, `locked_until`, `last_error`, `status`(pending·sending·done·dead·unknown). 행은 업무 변경과 **같은 트랜잭션** 안에서 쓰고(롤백되면 행도 없다), 전송만 커밋 뒤 워커가 한다. 재시도 간격 1·5·15·60·180·360·720분, 8번째 실패에 dead. 상태 전이·임대는 M0.2 ② 전이표. |
| 외부 효과 | 전달 보장은 「최소 한 번」. 워커는 행을 집을 때 `locked_until = now + 임대(기본 5분)`를 걸고 `sending`으로 바꾼 뒤 커밋하고 보낸다. 보낸 뒤 완료 기록 전에 죽으면 임대가 끝난 행을 다시 집는다. 그래서 ① 외부에 `idempotency_key`를 함께 보낸다(지원하는 대행사·PG), ② 지원하지 않으면 다시 보내기 전에 어댑터 `lookup(idempotency_key or provider_id)`로 결과를 재조회하고, 이미 처리됐으면 완료로 기록한다, ③ 재조회도 안 되는 어댑터는 `unknown`으로 두고 사람 확인 대기(운영 알림). 받는 쪽 핸들러도 `idempotency_key`로 중복을 버린다. 처리기 결과의 분류(재시도·dead·`unknown`)는 M0.2 ① 표. |
| 이벤트 | 이름 `<모듈>.<대상>.<과거형>`(예: `ai.proposal.decided`). 동기 신호(같은 트랜잭션)와 Outbox 비동기 둘. 목록은 `spec/events.md`. 비동기 구독(`@subscriber`·`(group, event_id)` 멱등)은 M0.2 ⑤. |
| 워커 | `manage.py kit_worker`: Outbox와 jobs를 `SELECT … FOR UPDATE SKIP LOCKED`로 집어 임대를 건다(위 「외부 효과」). Redis·Celery 없이 DB만. 박동을 `WorkerHeartbeat(worker_id, at)`에 30초마다 쓴다. |
| 상태 | `/healthz`(프로세스), `/readyz`(DB·Outbox 적체·워커 박동 90초 이내). 워커 박동 감시는 워커 밖에서 한다(M14). |

**Django**: `kit_core`. 확장 지점 — 테넌트 해석기(`TENANT_RESOLVERS`), `User` 모델은 고객 것(`AUTH_USER_MODEL`), 목록 정의 `ListSpec(model, search=[...], filters={...}, sorts=[...])`.
**Spring**: `kit-core` 스타터 — `TenantContext`(요청 범위 빈) + Hibernate 필터. 필터는 `find()`(ID 직접 조회)와 JPQL 벌크 쓰기에 걸리지 않으므로 `ScopedRepository.getScoped(id)`가 테넌트를 다시 비교하고, 벌크 쓰기·네이티브 쿼리는 `tenant_id` 조건을 강제하는 헬퍼만 허용(ArchUnit 시험으로 직접 사용 금지). `@Scheduled` 대신 같은 DB 대기열 워커. 우회 시험은 Django와 같은 벡터.
**시험 기준**: 다중 테넌트에서 문맥 없는 조회가 예외 / 테넌트 A 토큰으로 B 행 0건 / 우회 시험 — A 문맥에서 B 행 id로 `get_scoped`·FK 역참조·정방향 FK·`bulk_update`·`QuerySet.update` 모두 0건 또는 예외, 워커가 A 행을 처리하며 B 행에 닿지 않음 / 교차 테넌트 FK 시험 — A 예약의 `course`를 B 수업으로 바꾸는 `save`·`scoped_update`·`scoped_bulk_update` 모두 거부, `QuerySet.update(course=…)` 직접 호출은 `check_tenancy.py`가 CI에서 실패, JOIN 필터 `filter(course__name=…)`로 B 행 0건 / 필드 권한 시험(HTTP·MCP 공통 벡터) — `read_contact` 없는 주체가 `q=0101234`·`filter[phone]=…`·`sort=phone`·`filter[student__phone]=…`를 보내면 검색은 전화 필드를 무시해 결과 건수가 전화 값에 따라 달라지지 않고, 필터·정렬은 400 `invalid_filter`(없는 필드와 같은 응답) / 토큰 `tenant=A` + 헤더 `X-Tenant: B` → 400 `tenant_mismatch` / 멤버십 `disabled` 세션 → 403 / 목록 쿼리 벡터(허용 안 된 필드는 400 `invalid_filter`, 정렬 동률에서 순서 고정) / 허용 목록 밖 필드·`secret` 필드가 목록·MCP·내보내기 어디에도 없음 / Outbox: 롤백된 트랜잭션은 행 0, 업무 커밋 직후 프로세스를 죽여도 행이 남아 다음 워커가 보냄, 송신 성공 후 완료 기록 전 죽임 → 임대 만료 뒤 재조회로 중복 송신 0(fake 어댑터 송신 횟수 1), 8회 실패에 dead, 워커 둘이 같은 행을 집지 않음.
**범위 밖**: 테넌트별 DB·스키마 분리, 메시지 브로커.

### M0.1 코어 확장 — Slot·Slots·Adapter·Registry

**목적**: 바깥 구현을 꽂는 자리(포트)와 코드로 등록하는 이름 목록을 키트 전체와 고객 업무 앱이 한 꼴로 쓴다. 대표 결정 D6. 패키지 `sandcorp_kit.core.ext`(앱 라벨은 `kit_core` 그대로, 의존성 없음). 오류는 코어 오류 체계(M0.2 ① — `KitError` 아래 `Rejected`·`NotFound`·`Conflict`·`NotPermitted`·`NeedsHuman`·`Transient`, 설정 오류 `KitConfigError`) 위에 선다. 이 절의 경계 오류는 모두 설정 오류이고, 사람의 입력을 받는 `bind()`만 `Rejected`·`NotPermitted`로 바꿔 답한다(M0.2 ① 「설정 오류」·「공개 조회 매핑」).

**두 개념으로 나눈다** — 둘 다 「이름 → 구현」이지만 누가 고르느냐가 다르다.

| 개념 | 고르는 쪽 | 예 | 바뀌는 때 |
|---|---|---|---|
| Slot(자리) | 운영 설정·테넌트 바인딩 | `LlmProvider`, `Channel`, `Gateway`, `StorageBackend` | 배포·테넌트마다 |
| Registry(등록부) | 코드(데코레이터) | MCP 도구, AI 동작, 작업, 시트, 조건 연산자, Outbox topic | 코드를 고칠 때만 |

Slot은 자기 어댑터 이름표를 Registry 하나로 갖는다(`slot.adapters: Registry[str, 점 경로]`). 값이 클래스가 아니라 점 경로 문자열이라 앱 탐색 때는 어댑터 모듈을 import하지 않는다(아래 「적재 시점」). 키트 기본 어댑터는 Slot 선언에, 고객 어댑터는 고객 앱 `slots.py`의 `slot.adapter("erp", "myapp.adapters.ErpInventory")`로 이름을 단다. **설정에는 어댑터 이름만 쓴다** — 점 경로를 설정에 바로 쓰지 않는다(이름표를 거치지 않는 바인딩은 옵션 위치·기록 이름이 모호하고 구조 검사를 건너뛴다).

| 규약 | 내용 |
|---|---|
| `Slot[T]` | `name`(`<모듈>.<자리>`, 예 `notify.channel`), `interface`(Protocol 클래스 `T`), `cardinality`(`single` — 구현 하나, `keyed` — 키마다 하나: 키는 `keys`로 닫거나(`notify.channel`: email·sms·lms·alimtalk) `None`으로 연다(`ai.provider`: 경로가 부르는 이름)), `required`(빈 자리가 오류인가 — keyed는 키 집합으로 줄 수 있다), `default`(설정이 없을 때 쓸 어댑터 이름: 단수는 이름 하나, keyed는 `{키: 이름}` — 열린 keyed는 `"same_name"`(키와 같은 이름의 어댑터가 있으면 그것)도 된다, 없으면 `None`), `fake`(fake 어댑터 이름 — **필수**, 원칙 「외부 연동마다 가짜」), `adapters`(어댑터 이름표 Registry), `capabilities`(이 자리에서 쓸 수 있는 능력 이름의 닫힌 집합), `requires`(키 → 그 키에 필요한 능력 집합), `fallback`(keyed만, 선택 — 키 → 대체 키, 아래), `per_tenant`(테넌트 바인딩 허용). 해석: `slot.resolve(key=None) -> T`, 기록으로 해석: `slot.resolve_recorded(adapter, account_id, key=None) -> T`, 능력: `slot.supports(cap, key=None, *, recorded=None) -> bool`, 메타데이터: `slot.describe(key=None) -> Binding`(어댑터를 만들지 않는다). |
| `Slots` | 앱 하나의 Slot 묶음(이 뜻 하나만 가진다). 앱마다 `<앱>/slots.py`에 `SLOTS = Slots("notify", [channel])`. `kit_core`가 설치된 앱의 `slots.py`를 앱 적재 때 모아 이름 유일을 검사한다. 고객 업무 앱도 같은 방법으로 자기 Slot을 둔다(DDD 포트). Slot 이름은 교체할 수 없다. |
| `Adapter` | 구현 기반 클래스(ABC 아님 — `ClassVar` 선언만): `name`, `fake: ClassVar[bool]`, `capabilities: ClassVar[frozenset[str]]`, `required_options: ClassVar[frozenset[str]]`(계정 옵션에 꼭 있어야 하는 키 — 예 솔라피 `SENDER`는 문자 키에 바인딩될 때), `__init__(self, options: Mapping[str, object], *, account: AccountRef)`(계정 하나를 받는다), `health() -> Health`. fake 판정은 이 속성으로 한다(지금 `ai/connections.py`의 `startswith("fake")` 추측을 없앤다). 클래스 이름이 `Fake`로 시작하는데 `fake=False`이면 구조 오류. 어댑터는 키트 모델의 상태 열거형을 늘리지 못한다 — 대행사 고유 상태는 `provider_status`(원문) 같은 곁 칸으로만 남긴다. 어댑터 모듈은 최상위에서 설정을 읽거나 연결·파일·네트워크를 열지 않는다(import는 부작용 없음 — 아래 「적재 시점」). |
| capabilities | 능력 이름의 집합(`frozenset[str]`). Slot이 쓸 수 있는 이름을 닫아 두고(`Slot.capabilities`), 어댑터가 그 밖의 이름을 선언하면 구조 오류(오타 방지). 예: `notify.channel` {`lookup`, `tracks_delivery`}(지금 `Channel.can_lookup`·`tracks_delivery`), `payments.gateway` {`manual_confirm`, `partial_cancel`, `virtual_account`}(M9). 코드는 `slot.supports("lookup", key)`로 묻고, 이미 효과를 낸 기록은 `recorded=`로 그 기록의 어댑터를 묻는다. 요구 능력(`requires`)이 없는 바인딩은 구조 오류, 요청 때 없는 능력은 501 `feature_unavailable`. auth 소셜 `ProviderCaps`(K08)는 Slot이 아니다(아래 「Slot이 아닌 것」). |
| `Health` | `status`(ok·degraded·down·unknown), `detail`(사람용 한 줄, 비밀 없음), `checked_at`. 아래 「health」. |
| `Registry[K, V]` | 아래 「Registry」. |

**설정**

```python
SANDCORP_KIT = {
    "DEMO_MODE": False,       # 프로젝트 settings 가 환경 변수에서 읽어 넣는다
    "ALLOW_FAKE": False,      # fake 어댑터 해석 허용 — 개발·시험 settings 만 True
    "TESTING": False,         # override·isolated() 허용 — 키트·데모 시험 settings 만 True(ALLOW_FAKE 를 겸한다)
    "SLOTS": {                # 자리 이름 → 바인딩(단수) 또는 {키: 바인딩}(keyed)
        "notify.channel": {"email": "smtp", "sms": "solapi", "lms": "solapi",
                           "alimtalk": {"adapter": "solapi", "account": "main"}},
        "ai.provider": {"anthropic": "anthropic"},
        "storage.backend": "s3",
        "shop.inventory": "erp",          # 고객 자리·고객 어댑터도 이름표의 이름
    },
    "ADAPTERS": {             # 자리 이름 → 어댑터 이름 → 계정 별칭 → 계정
        "notify.channel": {
            "solapi": {
                "main": {"ID": "solapi-1", "TENANTS": "*",
                         "OPTIONS": {"API_KEY": ..., "API_SECRET": ..., "PF_ID": ..., "SENDER": ...}},
                "academy-b": {"ID": "solapi-2", "TENANTS": ["academy-b"], "OPTIONS": {...}},
            },
        },
        "ai.provider": {"anthropic": {"default": {"ID": "anthropic-1", "TENANTS": "*", "OPTIONS": {"API_KEY": ...}}}},
    },
}
```

| 규약 | 내용 |
|---|---|
| 바인딩 값 | 단수·keyed 공통으로 `"<어댑터 이름>"`(계정 별칭 `default`) 또는 `{"adapter": 이름, "account": 별칭}`. 어댑터 이름은 **그 Slot의** 이름표에 있어야 한다(`UnknownAdapter` — 등록된 이름 목록을 메시지에). 빈 문자열·`None`·그 밖의 형식은 구조 오류(빈 자리로 보지 않는다). |
| 계정 | `ADAPTERS[<자리>][<어댑터>][<별칭>]` — 옵션 이름공간은 (자리, 어댑터, 별칭)이다. 같은 어댑터 이름이 다른 자리에 있어도(`fake` 등) 섞이지 않는다. `OPTIONS`가 비어도 되는 어댑터(fake 등)는 계정 항목 없이 `default`로 해석된다. 바인딩이 가리킨 별칭이 없으면 `UnknownAccount`(그 어댑터의 별칭 목록을 메시지에, 비밀 없음). |
| 계정 정체성 | 별칭은 설정 안의 이름일 뿐이고, 정체성은 `ID`(불변 계정 ID — 바깥 계정 하나에 하나, 비밀 아님. 대행사 계정 ID·PG 상점 ID를 그대로 쓰기를 권한다)다. 기록은 별칭이 아니라 `ID`를 남긴다. 같은 (자리, 어댑터) 안에서 `ID`가 겹치면 구조 오류. 별칭을 다른 바깥 계정에 다시 쓰려면 `ID`도 바뀌어야 하고, 그러면 옛 `ID`를 가진 기록은 새 자격증명으로 해석되지 않는다(아래 「기록 해석」). |
| 테넌트 허용 | 계정의 `TENANTS`는 쓸 수 있는 테넌트 slug 목록 또는 `"*"`(명시 공용). 다중 테넌트(`TENANCY=multi`)에서 `per_tenant` 자리의 계정은 `TENANTS`가 필수, 단일 테넌트에서는 생략하면 `"*"`. 허용 목록 밖 테넌트로 bind하면 `AccountNotAllowed`(`NotPermitted`, 403) + 보안 기록, 해석·기록 해석에서 같은 상황(DB 복원·직접 수정 행)은 설정 오류 `BindingNotAllowed` + 보안 기록. |
| 옮긴 설정 | 계정 옵션은 모듈 절(`NOTIFY.SOLAPI`·`NOTIFY.SENDER`·`AI.PROVIDERS`)에서 `ADAPTERS`로 옮긴다. 용도 경로 `AI.ROUTES`·단가 `AI.PRICES`처럼 바인딩이 아닌 모듈 설정은 모듈 절에 남는다. |
| fake 허용 | fake 어댑터(명시 바인딩·빈 자리의 암묵 fake·override 인스턴스 모두)는 `DEMO_MODE` 또는 `ALLOW_FAKE`(또는 `TESTING`)일 때만 해석된다. **`DEBUG`는 보지 않는다.** 기본값은 둘 다 꺼짐 — settings에 아무것도 안 쓴 배포는 fake를 쓰지 못한다. 키트는 환경 변수를 직접 읽지 않는다(데모 settings가 `DEMO_MODE=1`을 옮긴다). |

**해석 순서** — **문맥 테넌트의 `SlotBinding` → 설정 `SLOTS`(키 단위 — 설정에 없는 키는 다음으로) → Slot `default` → Slot `fake`**. 앞의 셋이 모두 없는 자리(keyed는 키)를 「빈 자리」라 한다. 빈 자리가 `required`면 `SlotEmpty`(fake로 떨어지지 않는다 — 시험에서도), 아니면 fake로 해석되고 「fake 허용」 정책을 지난다. 지금 동작과의 대응: `notify.channel`은 `default={email: smtp, sms·lms·alimtalk: solapi}`라 설정 일부만 써도 나머지 키는 지금처럼 기본으로 채워진다. `ai.provider`는 열린 keyed + `default="same_name"`이라 `ROUTES`의 알려진 이름(`anthropic`·`openai`·`fake`)은 `SLOTS` 없이 지금처럼 해석되고, 어댑터 이름표에도 `SLOTS`에도 없는 키는 `UnknownKey`(설정 오류 `SlotMisconfigured`와 `KeyError`를 함께 상속 — 지금 `KeyError`를 잡는 호출이 그대로 동작. 키는 설정 `ROUTES`에서 오므로 `NotFound`가 아니다 — M0.2 ① 「공개 조회 매핑」).

**대체 사슬** — keyed Slot은 `fallback={키: 대체 키}`로 「이 키가 최종 실패하면 다음은 이 키」를 선언한다. 예: `notify.channel`은 `fallback={"alimtalk": "sms"}`(`sms`는 길이에 따라 `lms`로 — M6 길이 규칙). 사슬은 **어느 키로 넘어가는지만** 정한다. 언제 넘어가는지(최종 실패 확인 뒤, 1회, `fallback_of` 유일)와 무엇을 보내는지(`fallback_template`)는 그 모듈(M6 「대체 발송」)이 정한다 — 예외가 나면 다음 어댑터를 부르는 재시도 사슬이 아니다. 각 고리는 그 키의 바인딩으로 따로 해석된다. 고리·모르는 키는 구조 오류. `slot.chain(key) -> [키, …]`. AI의 대체 모델은 경로 `ROUTES`의 목록이 이미 맡으므로 이 사슬을 쓰지 않는다.

**공통 해석 경계** — 규칙이 한 입구에만 걸리지 않도록, 어댑터 인스턴스가 생기거나 바인딩이 받아들여지는 모든 길은 `sandcorp_kit.core.ext.boundary`의 같은 함수를 지난다. 진입점마다 검사를 따로 두지 않는다.

| 단계 | 하는 일 | 실패 |
|---|---|---|
| ① 선언 | 자리 이름·키(닫힌 keyed)·바인딩 형식·어댑터 이름표·계정 별칭·계정 `ID`, 빈 `required` | `UnknownSlot`·`UnknownKey`·`UnknownAdapter`·`UnknownAccount`·`SlotEmpty` |
| ② 테넌트 | 해석할 테넌트(문맥 또는 기록의 테넌트)가 계정 `TENANTS`에 있음. 다중 테넌트에서 `per_tenant` 자리를 문맥 테넌트 없이 해석하면 거부(설정 바인딩으로 떨어지지 않는다) | `BindingNotAllowed`(bind에서는 `AccountNotAllowed`)·`SlotTenantRequired` |
| ③ import | 선택된 어댑터 클래스만 import(실패하면 메시지에 필요한 extras 이름) | `AdapterImportError` |
| ④ 구조 | 인터페이스(Protocol 메서드마다 같은 이름의 호출 가능 속성 + 매개변수 이름·종류 일치), `capabilities` ⊆ Slot 집합, `requires` 충족, `fake` 선언 있음, `Fake…` 이름에 `fake=False` 아님, `required_options` ⊆ 계정 `OPTIONS` — 클래스마다 한 번 계산해 캐시 | `AdapterMismatch` |
| ⑤ 정책 | `DEMO_MODE`인데 fake 아님 → 거부(`DEMO_MODE`와 `DEMO_LIVE`가 함께 켜짐도 거부). fake인데 「fake 허용」 아님 → 거부. override 인스턴스도 그 클래스의 `fake`로 같은 판정 | `DemoModeViolation`·`FakeNotAllowed` |
| ⑥ 생성 | ①–⑤를 모두 지난 뒤에만 `__init__(options, account=…)` — 거부된 어댑터의 인스턴스는 생기지 않는다 | — |

모든 경계 오류는 `SlotMisconfigured`(코어 설정 오류 `KitConfigError` — `ImproperlyConfigured` 하위, `KitError` 아님) 아래에 있다. 정책 거부 `DemoModeViolation`·`FakeNotAllowed`도 설정 오류다 — 호출자가 고칠 수 없으므로 403이 아니라 HTTP 500 `internal_error`·MCP `-32603`·Outbox `dead`·`JobRun` `failed`(모두 운영 알림)·CLI 종료 1이다. `bind()` 입구만 사람의 입력이므로 `Rejected`(`invalid_binding`)·`AccountNotAllowed`(`NotPermitted` 403)로 답한다. 입구별 매핑 표는 M0.2 ①. 이 경계를 지나야 하는 입구:

| 입구 | 경로 | 경계에서 쓰는 단계 |
|---|---|---|
| HTTP 요청 | 요청 처리 중 `slot.resolve` | ①–⑥(문맥 테넌트) |
| 워커 | `kit_worker`의 Outbox 처리기·`kit_jobs` 작업 | ①–⑥(행의 테넌트) |
| 관리 명령 | 모든 `manage.py` 명령의 `resolve`(셸 포함) | ①–⑥ |
| bind | `kit_slots bind`·`unbind`·`SlotBinding` 저장(모델 `clean`이 아니라 저장 함수 하나 `bind()` — 관리 화면·명령·시험이 모두 이것을 부른다) | ①–⑤(생성 없이) |
| 기록 조회 | `slot.resolve_recorded`(재조회·상태 조회·취소·환불·웹훅 재조회) | ①–⑥(기록의 테넌트·어댑터·계정 `ID`) |
| health | `kit_check --health`·`kit_watchdog`의 `health()` | ①–⑥ |
| 점검 | system check `kit_core.E1xx`·`kit_check`(설정 바인딩 전부 + DB `SlotBinding` 전부) | ①–⑤(생성 없이) |
| 시험 override | `slot.override`·`Registry.override`·`isolated()` | `TESTING`일 때만 열린다(아니면 `ImproperlyConfigured`), 넣는 인스턴스는 ④·⑤ |
| watchdog 직접 알림 | `kit_watchdog`이 Outbox를 거치지 않고 보내는 알림(M14) | ①–⑥(Outbox만 건너뛰고 Slot 정책은 지난다) |

**적재 시점**

| 때 | 읽는 것 | 보장 |
|---|---|---|
| 앱 탐색(`AppConfig.ready`) | 각 앱 `slots.py`(Slot 선언·점 경로 문자열)와 등록 모듈만 — 어댑터 모듈은 import하지 않는다 | 키트는 어떤 extras 없이도 뜬다. `slots.py`가 어댑터 모듈을 직접 import하면 AST 검사 실패 |
| system check(`manage.py` 명령 전부 — `check`·`migrate`·`runserver`·`kit_worker`·`kit_jobs`·시험) | 설정 바인딩마다 경계 ①–⑤, 선택된 클래스만 import | 구성 오류는 명령 시작 전에 실패. 고르지 않은 어댑터의 extras는 없어도 된다 |
| WSGI·ASGI 기동 | `sandcorp_kit.core.wsgi.application`(K32 이미지가 쓴다)이 같은 kit 검사를 기동 때 돈다 | gunicorn도 구성 오류로 시작하지 않는다 |
| 검사 없이 뜬 프로세스(직접 `get_wsgi_application()` 등) | — | 첫 `resolve`가 같은 경계에서 같은 오류로 실패한다(조용한 fake·잘못된 계정 0). 「시작 때 오류」는 위 세 경로에서만 약속한다 |

**테넌트 바인딩**

| 규약 | 내용 |
|---|---|
| 대상 | `per_tenant=True`인 Slot만: `notify.channel`(테넌트마다 솔라피 계정·발신번호·발신 프로필), `payments.gateway`(테넌트마다 PG 상점). `ai.provider`·`storage.backend`는 아니다(비용 한도는 M17 규칙 값이 테넌트별(`UsageLimit`), 저장소는 키 접두어로 갈린다). |
| `SlotBinding` | `kit_core` 모델, `TenantScoped`: `tenant`, `slot`, `key`(keyed면 키, 단수면 `""`), `adapter`, `account`(별칭). `(tenant, slot, key)` 유일. **비밀은 DB에 두지 않는다** — 행은 계정 이름만 갖고, 옵션은 설정 `ADAPTERS`에서 읽는다. 저장은 `bind()` 하나로만(경계 ①–⑤ — 계정이 설정에 있고, 그 Slot 어댑터이고, 그 테넌트가 `TENANTS`에 있음). DB 복원·직접 수정으로 들어온 행도 해석 때 같은 경계를 지나므로, 허용 밖 계정은 실행되지 않고 `kit_check`가 그 행을 실패로 보고한다. |
| 기록 해석 | 외부 효과를 내는 기록은 **첫 효과 전에** (어댑터, 계정 `ID`)를 고정하고, 그 뒤의 모든 호출은 `resolve_recorded`로 그 계정을 쓴다 — 지금 테넌트 바인딩이 아니다. 기록된 `ID`를 가진 계정이 설정에 없으면(별칭이 다른 바깥 계정으로 바뀐 경우 포함) 그 호출은 `unknown`·운영 알림이고 다른 계정으로 대신하지 않는다. 기록된 계정이 지금 그 테넌트에 허용되지 않아도 거부·보안 기록. |
| 고정 시점 | 알림: Outbox 임대를 쥔 처리기가 `Message.adapter`·`account_id`가 비었으면 해석해 `status=sending`과 **같은 저장**으로 남긴 뒤에 `send`를 부른다(지금 `delivery.py`는 `sending`을 저장한 뒤 호출 — 그 저장에 두 칸을 더한다). 재시도·`lookup`·`status`·`supports("lookup", recorded=message)`는 고정값으로. 대체 발송 `Message`는 새 기록이라 자기 첫 발송 때 고정한다. 결제: `prepare`가 `Payment.adapter`·`account_id`를 만들 때 고정하고 `complete`·`confirm_manual`·`cancel`·`fetch`·웹훅 재조회가 그것을 쓴다. |
| 계정 옮기기 | 바깥 계정을 바꾸는 순서: 새 계정을 새 별칭·새 `ID`로 더함 → 바인딩을 새 별칭으로 → 옛 계정 항목과 옛 웹훅 엔드포인트는 그 `ID`의 미확정 기록(`Message`: queued·sending·accepted·unknown, `Payment`: ready·pending·waiting_deposit·unknown, 미확정 `Refund`)이 0이 될 때까지 유지. `kit_check`는 미확정 기록이 가리키는 `ID`가 설정에 없으면 실패하고, 옛 계정을 지워도 되는지(`kit_slots accounts`가 `ID`별 미확정 개수를 보인다) 알려 준다. |
| 기존 행 | X04 마이그레이션은 지금 행(`Message`·`WebhookEndpoint`, 결제가 생긴 뒤면 `Payment`)에 (어댑터, 계정 `ID`)를 채운다: 그 테넌트·채널에 해당하는 설정 계정이 정확히 하나면 그것으로, 아니면 비워 두고 `kit_slots unassigned`가 목록을 내어 사람이 `kit_slots assign`으로 정한다. 빈 행은 재조회하지 않고 `unknown`으로 남는다. |
| 웹훅 엔드포인트 | `WebhookEndpoint`(M6)·PG 웹훅 엔드포인트(M9)는 (테넌트, 어댑터, 계정 `ID`)에 묶인다 — URL의 `endpoint_id`가 셋과 웹훅 비밀을 정한다. 본문 id로 기록을 찾을 때 범위는 **(tenant, adapter, account_id, provider_id)** 이고 이 넷이 유일(빈 `provider_id` 제외)하다 — 같은 테넌트에 대행사 계정이 둘이고 바깥 id가 겹쳐도 다른 계정 기록에 붙지 않는다. 중복 키도 엔드포인트 단위(M6 ④). 바인딩과는 별개 행이다: 바인딩을 바꾸면 새 계정용 엔드포인트를 새로 등록하고, 옛 엔드포인트는 위 「계정 옮기기」 기한까지 둔다(그 사이 옛 엔드포인트의 정상 웹훅은 옛 계정으로 재조회). |
| 관리 | `manage.py kit_slots list`(자리·바인딩·출처·fake·능력·Registry 개수 표, 비밀 없음), `kit_slots bind <tenant> <slot> [<key>] <adapter> --account <별칭>`, `kit_slots unbind`, `kit_slots accounts`, `kit_slots unassigned`·`assign`. 바꿀 때마다 감사 `core.slot_binding.changed`. |
| 범위 밖 | 계정 비밀을 DB에 두는 셀프 온보딩(테넌트가 화면에서 자기 PG·대행사 계정을 넣음)은 후속 티켓 「DB 비밀(셀프 온보딩)」 — 선행 조건은 K31(암호화·키 회전), 비밀 수명주기(발급·회전·폐기·감사), 권한 모델(누가 계정을 넣고 바꾸나). 그때까지 `SlotBinding`은 계정 이름만 갖는다. |

**검사 표** — 위 경계를 어느 때 돌리느냐다. 같은 함수라 결과가 갈리지 않는다.

| 검사 | 어디서 | 실패 |
|---|---|---|
| 경계 ①–⑤를 설정 바인딩 전부에 + `fallback` 사슬의 모르는 키·고리 + Registry 봉인 뒤 등록(아래) | system check `kit_core.E1xx`, WSGI 기동 검사 | 오류 |
| 경계 ①–⑤를 DB `SlotBinding` 전부에, 미확정 기록이 가리키는 계정 `ID`가 설정에 있음 | `kit_check`(M14)·`kit_check --demo`(K33) | 0 아닌 종료 |
| 경계 ⑤ — `DEMO_MODE`의 fake 아닌 바인딩, 「fake 허용」 없는 fake(빈 자리의 암묵 fake 포함) | 위 둘 + 배포 점검 `check --deploy`(`kit_core.E111`) + **모든 해석 때** | 오류 / 예외 |
| 네트워크 `health` | `kit_check --health`(선택), `kit_watchdog` | 기동과 무관(아래) |

**health**

| 규약 | 내용 |
|---|---|
| 호출 | 공급자마다 **문서에 근거가 있는** 과금·발송·쓰기 없는 읽기 엔드포인트 하나를 어댑터 docstring과 `spec/modules/core.md`의 표에 출처와 함께 고정한다. 근거가 없거나 불확실하면 `unknown`을 돌려주는 기본 구현을 그대로 쓴다. fake는 언제나 `ok`. |
| 기한 | 호출 하나의 **절대 기한 3초**(DNS·연결·응답 읽기를 모두 포함 — 별도 스레드에서 돌리고 기한에 끊는다), 넘으면 `down`. 예외를 내지 않는다(예외 → `down`). `detail`에는 상태 코드와 짧은 원인만 — 비밀·응답 본문 없음. |
| 호출 수 | (자리, 어댑터, 계정 `ID`)로 중복을 없앤 뒤 계정마다 한 번. 같은 계정은 15분 안에 다시 부르지 않는다(마지막 결과 재사용). 동시 4개, `kit_check --health` 한 번의 전체 예산 20초(넘은 계정은 `unknown`). 429는 `degraded`이고 그 계정의 다음 호출을 두 배로 미룬다(최대 4시간). |
| 기동과 분리 | 기동(system check·WSGI 검사·`kit_check` 기본)은 health를 부르지 않는다 — 구성 오류만 실패시키고, 대행사 장애 중에도 재배포·기동이 된다. `/readyz`에도 넣지 않는다(바깥 장애는 Outbox 재시도가 맡는다). |
| 감시 | `kit_watchdog`(M14)이 주기마다 위 규칙으로 부르고, 같은 계정이 연속 두 번 `down`이면 알림(같은 문제는 1시간에 1번 — M14). `unknown`·`degraded`는 알림하지 않고 `kit_slots list`에만 보인다. `kit_check --health`는 `down`만 실패, 나머지는 경고. |

**Registry**

| 규약 | 내용 |
|---|---|
| 꼴 | `Registry[K, V](name, *, identity, validate)`. `register(key, value)`(데코레이터는 각 모듈이 이 위에 얹는다), `get(key)`, `all()`, `override(entries, *, clear=False)`. 모든 Registry는 전역 목록 `registries()`에 이름으로 올라간다(이름 겹침 오류, 전역 목록과 Slot 이름은 교체 불가). |
| 검증 | `validate(key, value)`는 Registry가 갖는다 — `register`·`replace=True`·`override`가 **모두** 이것을 부른다. 모듈의 필수 검증은 데코레이터가 아니라 여기 둔다: sheets는 `save_row`·`key_fields`·`UniqueConstraint`·열 검사, MCP는 이름 형식·예약 인자(`confirm_token`)·구체 스코프·쓰기 서비스 경계, jobs는 `missed`·`scope`·`timeout`·`retries`, Outbox는 처리기 형식. 공개 `SHEETS`·`TOOLS`·`ACTIONS`·`JOBS`를 직접 `register`해도 검증은 빠지지 않는다. |
| 같음 | `identity(value)`가 같으면 같은 것이다 — 객체 동일성이 아니다(모듈을 다시 적재하면 함수 객체가 바뀌므로). 같으면 새 값으로 갱신(메타데이터 반영, 순서 유지), 다르면 `RegistryConflict`, `replace=True`일 때만 다른 것으로 바꾼다. 모듈별 기준은 아래 표. `RegistryConflict`는 코어 설정 오류 `KitConfigError` + `ValueError`(지금 `ValueError`를 기대하는 jobs·연산자 시험이 그대로 통과) — 호출자 응답 갈래(`Conflict`)가 아니다. |
| 봉인 | 등록은 앱 적재(`ready`) 때만 한다 — 각 앱 `ready`가 자기 등록 모듈을 import한다. 모든 앱 `ready`가 끝나면(「초기 탐색 완료」) Registry를 봉인한다. 봉인 뒤 `register`(지연 import로 처음 실행된 데코레이터 포함)는 `RegistryConflict`가 아니라 `ImproperlyConfigured("등록은 앱 적재 때")`, 봉인 뒤 새 Registry 생성도 같다. 그래서 시험 사이에 「한 번만 실행되는 등록」이 사라지는 일이 없다. |
| 시험 | `TESTING`일 때만: `REG.override({…})`(더하거나 바꿈, `validate`를 지남), `REG.override({}, clear=True)`(명시적 빈 등록부 — 지금 `test_jobs.py`의 `jobs` 고정구 대체), `sandcorp_kit.core.ext.testing.isolated()`(초기 탐색 완료 상태를 사진 찍고 되돌림 — 키트 `conftest.py` autouse). override는 겹쳐 쓸 수 있고 들어간 반대 순서로만 닫힌다(순서가 어긋나면 오류). 프로세스 전역 상태라 스레드 사이 격리는 하지 않는다 — 스레드를 쓰는 시험은 스레드를 띄우기 전에 override에 들어간다(pytest-xdist는 프로세스로 갈려 무관). Slot 바꾸기는 `slot.override({키: 인스턴스})`(지금 `use_provider`·`use_channels`)이고 같은 규칙이다. |

모듈별 동일성·갱신·없는 키 — 공개 조회의 지금 동작은 그대로 둔다.

| Registry | `identity` | 같은 것 다시 | 조회(그대로) |
|---|---|---|---|
| MCP `TOOLS` | 도구 이름 + 처리 함수 `(__module__, __qualname__)` | 메타데이터 갱신 | `all_tools()` 이름순, `find` 없으면 `None` |
| AI `ACTIONS` | 키 + 실행 함수 `(__module__, __qualname__)` | 갱신 | `all_actions()` 키순, `find` 없으면 `UnknownAction` |
| 연산자 `OPERATORS` | 함수 `(__module__, __qualname__)` | 갱신 | 조건 평가에서 미등록 연산자 → 거짓(지금처럼) |
| Outbox `HANDLERS` | 처리기 클래스 `(__module__, __qualname__)` | 갱신 | `handler_for` 없으면 `None`, 미등록 topic `enqueue` → `LookupError` |
| jobs `JOBS` | 함수 `(__module__, __qualname__)` | 갱신 | `all_jobs()` 키순, `get` 없으면 `None` |
| sheets `SHEETS` | 시트 키 + 모델 | 새 정의 반영(지금처럼) | `registered(key)` 없으면 `None` |
| 전이표 `MACHINES`(M0.2 ②) | (모델 라벨, 상태 필드) | 갱신 | `machine_for(model)` 없으면 `None`, `validate` = 열거형 대조·끝 상태 간선·`initial` |
| 운영 설정 `OPS`(M0.2 ④) | 이름 + 선언 위치 `(__module__)` | 갱신 | 선언 `ops_setting(...)`(이름 겹침은 설정 오류)과 조회·갱신을 가른다 — 갱신 `update_ops_settings`에서 등록부 밖 이름이면 `Rejected(unknown_setting)`(M0.2 ④ 「바꾸기」), `validate` = 형식·기본값 범위·비밀 금지 |
| 구독자 `SUBSCRIBERS`(M0.2 ⑤) | (이벤트, 그룹) + 함수 `(__module__, __qualname__)` | 갱신 | `subscribers_for(event)` 그룹순, `validate` = `events.md` 이름·`subscribers.py` 위치 |

**옮길 것** (출시 전이라 호환층은 두지 않는다 — 옛 이름은 지운다)

| 지금 | 옮긴 뒤 | 비고 |
|---|---|---|
| `ai.providers.provider(name)` | `ai.slots.llm_provider.resolve(name)` | 인스턴스는 해석마다 새로(지금 모듈 캐시 `_default` 없앰). 모르는 이름은 `UnknownKey`(`KeyError` 상속) |
| `ai.providers.use_provider(name, p)` | `llm_provider.override({name: p})` | |
| `SANDCORP_KIT["AI"]["PROVIDERS"][<n>]` | `SANDCORP_KIT["ADAPTERS"]["ai.provider"][<n>]["default"]` | `ai.checks.PROVIDERS` 고정 집합 → Slot `adapters` |
| `notify.channels.channel_for(kind)`·`channel_paths()` | `notify.slots.channel.resolve(kind)`·`channel.describe(kind)` | |
| `notify.channels.use_channels({...})` | `channel.override({...})` | |
| `Channel.can_lookup`·`Channel.tracks_delivery` | `capabilities` {`lookup`, `tracks_delivery`}, `channel.supports("lookup", kind, recorded=message)` | |
| `notify` 대체 발송의 `alimtalk` → `sms`/`lms` 하드코딩 | `channel.chain("alimtalk")` | 판단(최종 실패·1회·문구)은 M6 그대로 |
| `SANDCORP_KIT["NOTIFY"]["CHANNELS"]` | `SANDCORP_KIT["SLOTS"]["notify.channel"]` | 빠진 키는 Slot `default`로 채움(지금 병합과 같음) |
| `SANDCORP_KIT["NOTIFY"]["SOLAPI"]`·`["SENDER"]` | `ADAPTERS["notify.channel"]["solapi"][<별칭>]["OPTIONS"]`(`SENDER` 포함) | 아래 「발신번호」 |
| `solapi.sender()`·`message_body(message)` | `message_body(message, sender=self.options["SENDER"])` | 전역 sender 함수 없앰 |
| `SolapiChannel(transport=None)`·`AnthropicProvider(transport=None)` | `(options, *, account, transport=None)` | 설정을 스스로 읽지 않는다 |
| `Message`(어댑터·계정 칸 없음) | `Message.adapter`·`account_id` + 유일 (tenant, adapter, account_id, provider_id) | `WebhookEndpoint.account_id`도. 기존 행은 위 「기존 행」 |
| `mcp.registry._tools`·시험 도우미 `registered(*tools)` | `mcp.registry.TOOLS: Registry[str, Tool]`·`TOOLS.override(...)` | MCP 시험 도우미만 없앤다. `@tool`·`find`·`all_tools`·`visible` 그대로 |
| `ai.actions._actions`·`unregister(key)` | `ai.actions.ACTIONS`·`override` | `@action`·`find`·`all_actions` 그대로 |
| `ai.rules._operators`·`@operator` | `ai.rules.OPERATORS`(기본 연산자를 앱 적재 때 등록) | `@operator` 그대로 |
| `core.outbox._handlers`·`register(topic, h)` | `core.outbox.HANDLERS` | 같은 topic에 다른 처리기 클래스면 `RegistryConflict`(지금은 조용히 덮어씀 — 의도한 변경) |
| `jobs.registry._jobs`·`unregister(key)`, `test_jobs.py`의 `monkeypatch.setattr(registry, "_jobs", {})` | `jobs.registry.JOBS`, `JOBS.override({}, clear=True)` | `@periodic`·`get`·`all_jobs` 그대로 |
| `sheets.spec._registry`·`register(spec)` | `sheets.spec.SHEETS` | 공개 `register`·조회 `registered(key)` 그대로(`SheetSpec` 검증은 `SHEETS.validate`로) |
| `ai.connections._notify`·`_ai`의 fake 추측 | `slot.describe` | 아래 「연결 응답」 |
| `core.transitions.MACHINES`·`core.ops.OPS`·`core.events.SUBSCRIBERS`(M0.2가 모듈 수준 사전으로 둠) | 같은 이름의 `Registry` | 공개 선언(`StateMachine`·`ops_setting`·`@subscriber`)과 조회 이름 그대로, 앱 적재 때 겹침 검사는 `validate`·`RegistryConflict`로 |

**발신번호** — `kit_notify.E001`은 계정마다 돈다: SMS·LMS 키가 (설정 또는 `SlotBinding`으로) 가리키는 계정마다, 그 어댑터의 `required_options`에 `SENDER`가 있으면(솔라피) 그 계정 `OPTIONS.SENDER`가 비어 있으면 오류. fake(기본 암묵·명시)는 검사하지 않는다. 고객 어댑터는 자기 `required_options`로 같은 검사를 받는다. 지금 조건(「SOLAPI 설정이 있거나 문자 채널을 명시」)은 「문자 키의 바인딩이 `required_options`를 가진 어댑터」로 바뀐다.

**연결 응답** — `GET /kit/ai/connections`의 알림·AI 항목은 `slot.describe`가 주는 **문맥 테넌트의 유효 바인딩**(출처: tenant·settings·default·implicit_fake, 어댑터 이름, 계정 별칭, `fake`)을 읽는다 — 어댑터를 만들지 않고 `health`도 부르지 않는다. 표시 범위는 지금과 같다: 알림은 `notify.channel`의 닫힌 키 넷(기본으로 채운 키도 나온다 — `source=default`), AI는 `ROUTES`가 부르는 이름(경로에 없는 계정·키는 나오지 않는다). 응답 키·정렬은 그대로, `status`는 `fake`·`configured`. 바뀌는 것: 상태가 이름 추측이 아니라 `Adapter.fake`이고, 다중 테넌트에서 테넌트 바인딩이 반영된다.

**Slot이 아닌 것** — 「확장 지점」이라도 다음은 Slot·Registry로 옮기지 않는다.

| 대상 | 이유 |
|---|---|
| `perm.rules`(`@rule`) | (스코프, 모델)마다 여럿·순서 있음·같은 이름은 갈아 끼움, 모든 권한 판정의 뜨거운 길 — 이름 하나에 값 하나인 Registry와 뜻이 다르다 |
| auth 소셜 제공자(`PRESETS`·`ProviderCaps`)와 그 HTTP 호출(M2), CIMD 조회(K10) | 구현이 아니라 엔드포인트·형식 자료이고 사용자가 시작한 읽기·인증 왕복이다. 가짜는 어댑터가 아니라 HTTP 가짜 서버(`auth.testing.FakeProviders`). 공개 데모는 소셜 로그인·CIMD를 끈다(K33) |
| Django `EMAIL_BACKEND`를 쓰는 인증 메일(K07 재설정) | Django 자체 교체 지점. 공개 데모는 `kit_check --demo`가 콘솔·locmem 백엔드를 요구한다(K33) |
| `TENANT_RESOLVERS`, `on_first_social_login`·`extra_claims` 같은 훅 | 순서 있는 함수 목록·함수 하나 — 바깥 서비스가 아니고 fake가 필요 없다 |
| M10 PDF 렌더러 | 언어마다 구현 하나(WeasyPrint·openhtmltopdf)이고 시험은 실제 렌더 결과를 본다 |

**불변식**

① **대상 외부 효과** — 키트가 바깥 서비스에 발송·과금·쓰기·저장을 일으키거나 그 결과를 조회하는 호출(알림, AI, 결제, 파일 저장소, watchdog 알림)은 모두 Slot 뒤에 있고 Slot마다 fake가 있다. 위 「Slot이 아닌 것」 표가 명시 예외의 전부다.
② 키트·고객 코드는 어댑터를 직접 만들지 않고 공통 해석 경계만 쓴다. `tools/check_adapters.py`(별도 파일, `check_tenancy.py`와 같은 CI 단계): `Adapter` 하위 클래스(키트와 `slots.py`에 이름표로 단 고객 클래스)의 직접 호출, 별칭(`X = SolapiChannel`, `from … import SolapiChannel as X`) 호출, `functools.partial`·`getattr`·`import_string`·`importlib.import_module`로 어댑터 모듈·클래스를 얻는 것, `slots.py`의 어댑터 모듈 import를 금지한다. 예외는 `core/ext/boundary.py`와 `tests/`·`testing.py`·`example/tests/`뿐. AST가 못 잡는 동적 경로(문자열을 조립한 import)는 실행 중 경계가 잡는다 — 경계 밖에서 만든 인스턴스는 `override`·`resolve` 어디에도 들어가지 못한다(override는 ④·⑤를 지남).
③ fake 정책은 해석 때 언제나 선다: `DEMO_MODE`에서 fake 아닌 인스턴스는 만들어지지 않고, `DEMO_MODE`·`ALLOW_FAKE`·`TESTING`이 모두 꺼진 프로세스에서 fake 인스턴스는 만들어지지 않는다. 배포 점검(`check --deploy`·`kit_check`)은 같은 판정을 미리 돌린다.
④ 외부 효과의 재조회는 첫 효과 전에 고정한 (어댑터, 계정 `ID`)로.
⑤ `sandcorp_kit.core.ext`는 표준 라이브러리와 Django만 import한다 — extras는 어댑터 모듈 안에서만(PR #69 #66).
⑥ 기록(Outbox 행·`Message`·`Payment`·감사)에는 어댑터 클래스 경로가 아니라 Slot 이름 + 어댑터 이름 + 계정 `ID`를 남긴다 — 어댑터 구현을 갈아도 옛 행을 다시 처리할 수 있다.

**Spring** — 이름과 뜻이 같다.

| Django | Spring(`kit-core`) |
|---|---|
| `Slot[T]` | `SlotDefinition<T>`(이름·인터페이스·cardinality·required·default·fake·capabilities·requires·fallback·perTenant) 빈 |
| `Slots` | 모듈 자동 구성(`@AutoConfiguration`)이 내는 `KitSlots` 빈 — 시작 때 모아 이름 유일 검사 |
| `Adapter` | 인터페이스 구현 빈 + `KitAdapter`(`name`, `isFake`, `capabilities: Set<String>`, `requiredOptions`), `health`는 Actuator `HealthIndicator`로도 노출(단 `readiness` 그룹에는 넣지 않는다) |
| 공통 해석 경계 | `KitSlotResolver` 하나 — 위 단계 ①–⑥과 입구 표가 같다 |
| `Registry[K, V]` | `KitRegistry<K, V>` — 같은 형식 빈 목록(`List<T>` 주입)을 이름으로 모아 `validate`를 거쳐 겹치면 기동 실패 |
| 설정 `SLOTS`·`ADAPTERS`·`DEMO_MODE`·`ALLOW_FAKE` | `sandcorp.kit.slots.*`·`sandcorp.kit.adapters.*`·`sandcorp.kit.demo-mode`·`sandcorp.kit.allow-fake`(`@ConfigurationProperties`) — 프로필이 아니라 이 설정으로 판정 |
| `SlotBinding` | 같은 표 |
| 시작 검사 | `SmartInitializingSingleton`에서 같은 검사(Spring은 기동마다 돈다) + 실행 중 `KitSlotResolver` |
| `isolated()`·`override` | 시험 문맥 분리 + `@TestConfiguration`으로 fake 빈 바꾸기(`allow-fake`가 켜진 시험 문맥만) |

**시험 기준**

- 구조: 빈 `required` 자리·모르는 어댑터(오류 메시지에 등록된 이름 목록)·모르는 키·모르는 계정 별칭·빈 문자열 바인딩·메서드 이름이나 매개변수가 다른 어댑터·Slot 집합 밖 능력·`required_options` 없는 계정·`Fake…` 이름에 `fake=False`·같은 (자리, 어댑터)에 겹친 계정 `ID` → 각각 system check 오류이고, check를 건너뛴 같은 상태에서 `resolve`도 같은 오류(인스턴스 0).
- 기본값: `notify.channel` 설정에 `sms`만 → 나머지 키는 기본 어댑터, `required` 자리는 시험 설정에서도 fake로 떨어지지 않음, `ai.provider` 설정 없이 `ROUTES`의 `anthropic` 해석·모르는 이름 → `KeyError`로 잡힘.
- fake 정책(입구마다): 「fake 허용」 없음 + 빈 자리 → HTTP 요청·워커 처리기·관리 명령·`kit_slots bind`(fake 바인딩)·기록 조회·`kit_check --health`·`check --deploy` 각각 거부(`FakeNotAllowed` 또는 E111), `DEBUG=True`여도 같음. `DEMO_MODE` + smtp 바인딩 → 같은 입구 각각 `DemoModeViolation`·SMTP 연결 0. 시작 뒤 `bind`로 fake 아닌 계정을 넣거나 DB 행을 직접 바꿔도 다음 해석에서 거부. 열린 keyed 자리의 처음 보는 키도 같은 판정. `TESTING` 아닌 프로세스에서 `override` → 오류, `DEMO_MODE`에서 fake 아닌 인스턴스로 `override` → `DemoModeViolation`.
- 적재: 최소 설치(extras 없음)에서 키트 적재·`check` 통과, 고르지 않은 어댑터의 extras 없음 → 통과, 고른 어댑터의 extras 없음 → extras 이름을 담은 check 오류와 첫 `resolve`의 같은 오류 — 깨끗한 가상 환경 CI 잡에서.
- 대체 사슬: 알림톡 최종 실패 → `sms` 키(90바이트 넘으면 `lms`) 어댑터로 대체 1회, 사슬에 고리(`sms` → `alimtalk`) → check 오류.
- 테넌트·계정: A·B가 다른 솔라피 계정(fake 어댑터가 계정 `ID`를 기록) → A 문맥 발송은 A 계정, B는 B, 바인딩 없는 테넌트는 설정 계정(그 계정 `TENANTS`가 허용할 때만). 다중 테넌트에서 문맥 없이 해석 → `SlotTenantRequired`(설정 오류). B에만 허용된 계정을 A에 bind → 거부, DB에 직접 넣은 같은 행 → 해석 거부·`kit_check` 실패. 발송 시작 저장 직후 워커를 죽이고 바인딩을 바꿈 → 재시도·`lookup`은 옛 계정. 같은 별칭을 다른 `ID`로 바꿈 → 옛 메시지 상태 조회는 새 자격증명을 쓰지 않고 `unknown`·알림, `kit_check` 실패. 같은 테넌트 두 계정에 같은 `provider_id` → 각 엔드포인트 웹훅이 자기 계정 기록만 재조회. A 계정 엔드포인트로 B 메시지 id → 무시·보안 기록. 바인딩을 바꾼 뒤 옛 엔드포인트의 정상 웹훅 → 옛 계정으로 재조회.
- Registry: 같은 키에 다른 값 → `RegistryConflict`(`ValueError`로도 잡힘), 같은 identity 다시(모듈 재적재 흉내 — 새 함수 객체) → 메타데이터 갱신·충돌 없음, `replace=True` → 바뀜, `validate`를 어기는 값을 공개 `SHEETS`·`TOOLS`에 직접 `register`·`replace`·`override` → 각각 거부, 봉인 뒤 지연 등록 → 오류, 없는 키 → 모듈별 표의 지금 동작.
- 시험 도구: `isolated()` 안에서 더한 도구·동작·작업·바꾼 Slot이 밖에서 사라지고 앱 적재 때 등록된 것은 남음, `JOBS.override({}, clear=True)` 안에서 데모·MCP 작업 0, 중첩 override 순서 어긋남 → 오류.
- health: 3초 넘는 가짜(DNS 지연 흉내 포함) → 3초 안에 `down`, 예외 → `down`, 같은 계정 두 바인딩 → 호출 1번, 429 → `degraded`·다음 호출 미룸, 전체 예산 초과 → `unknown`, `detail`에 비밀 없음, 모든 계정 `down`이어도 기동·`kit_check`(기본) 통과.
- 연결 응답: 응답 키·정렬이 지금 시험과 같고, `Fake`로 시작하지 않는 고객 fake 어댑터가 `fake`, 기본으로 채운 키는 `source=default`, 테넌트 바인딩이 반영됨, 호출 중 어댑터 생성·`health` 0.
- 옮긴 뒤 기존 시험 전부 그대로 통과(시험 파일의 import·덮어쓰기 호출만 이전 표대로 바꿈).

**범위 밖**: DB에 계정 비밀 저장(위 「테넌트 바인딩」 범위 밖 — 후속 티켓), 실행 중 설정 재적재, 어댑터 플러그인 배포(entry points).

### M0.2 코어 도메인 도구 — 오류·전이표·외부 HTTP·운영 설정·구독·전화번호

**목적**: 모듈마다 따로 짜던 여섯 가지 도메인 규칙을 코어에 한 벌 두고, 규칙이 걸려야 하는 **모든 입구**를 도구마다 표로 고정한다. 대표 결정 D7. 모두 `sandcorp_kit.core` 안(`kit_core`), 표준 라이브러리와 Django만 쓴다 — extras를 끌지 않는다. 이 절은 M0.1(Slot·Registry, D6)보다 **먼저** 구현한다(6.2b Y01–Y18 → 6.2a X01–X04). **범위는 지금 동작을 한 자리로 모으는 데까지다** — 임대 의미·수신 거부 단위·처리 기록 보관 같은 기존 의미는 바꾸지 않고, 바꾸는 것은 끝의 「옮길 때 동작 보존」 C 번호에 적은 것뿐이다. 지금 코드에 이미 있는 구멍은 이 절에서 고치지 않고 「기존 결함」(공통 끝)으로 적는다. M0.1의 경계 오류는 ① 「설정 오류」를 따르고, M0.1의 `Registry`가 들어오면 이 절의 등록 표 셋(전이표 `MACHINES`·운영 설정 `OPS`·구독자 `SUBSCRIBERS`)을 X03이 `Registry`로 옮긴다(아래 「등록 표」).

넣지 않는 것: Repository 계층, 복식부기 원장, rate limit, 선언형 조건(규칙 조건은 M5 그대로), plan-execute-undo.

**완료 조건 두 가지(여섯 도구 공통, 6.2b 모든 티켓)** — ① **입구마다 시험**: 도구마다 아래 「입구 표」의 입구 하나하나에 성공·거부 시험이 있다(그 티켓에 없는 입구는 표에 「해당 없음 — <티켓>」로 적는다). 한 입구에서만 시험한 규칙은 완료가 아니다. ② **기존 동작 호환 벡터**: 옮기기 전 동작(HTTP 상태·본문·머리·감사·보안 기록·전이 결과·콜백 호출)을 옮기기 **전에** 벡터로 찍어 두고(`spec/vectors/core/compat/<도구>/`), 옮긴 뒤 같은 벡터가 통과한다. 의도한 변경은 끝의 「옮길 때 동작 보존」 표의 C 번호에 있는 것뿐이다.

#### ① 도메인 오류 체계 — `sandcorp_kit.core.errors`

`KitError(message="", *, code=None, fields=None, extra=None)` 아래 갈래 여섯. 호출자에게 답하는 모든 키트 오류는 정확히 한 갈래에 속한다. 갈래가 **기본 동작**(HTTP 상태 기본값·MCP 결과·워커 처리)을 정하고, 하위 클래스는 `code`·`status`·`security`·`headers()`·`audit`만 바꾼다. 응답 모양은 M0 「오류 형식」 그대로.

| 갈래 | 기본 `code`/HTTP | 뜻 | 하위 클래스가 바꿀 수 있는 것 |
|---|---|---|---|
| `Rejected` | `rejected` 400 | 입력·업무 규칙 위반. 같은 입력으로 다시 해도 같다(같은 결산 주기 안에서 — 예산). `fields`에 어느 칸인지 담는다 — `Rejected.at(field, code, message)` | 400·413·422·429·501 |
| `NotFound` | `not_found` 404 | 없는 대상. 다른 테넌트의 행도 이것(존재를 드러내지 않는다) | — |
| `Conflict` | `conflict` 409 | 지금 상태로는 못 한다(전이 불가·남이 먼저 바꿈·이미 함). 다시 읽고 판단하면 달라질 수 있다 | — |
| `NotPermitted` | `forbidden` 403 | 인증·권한·테넌트 경계 거부. 이름은 내장 `PermissionError`(`OSError` 하위)와 겹치지 않게 했다 — M0.1도 이 이름을 쓴다 | 400·401·403·429, `security`, `headers()`(`WWW-Authenticate`) |
| `NeedsHuman` | `needs_human` 500 | 자동으로 더 갈 수 없다 — 결과를 모름(보냈는지 모름), 운영자가 확인해야 함. 실패로 세지 않고 사람 확인 대기로 둔다 | 500·502, 확인 대기 리소스를 만드는 비동기 API만 202(아래) |
| `Transient` | `unavailable` 503 | 일시 장애(바깥 서비스·네트워크). 시간이 지나면 될 수 있다. `retry_after`(초, 선택) | 503·429 |

- **`NeedsHuman`의 HTTP**: 지금 두 오류(`AiNotConfigured`·`PromptMissing`)는 500을 그대로 둔다. 202는 「확인 대기 리소스를 만들고(행 id), 그 리소스의 조회 API와 상태 전이를 계약으로 주는」 비동기 API만 쓴다 — 응답 본문 `{"status": "needs_human", "id": …, "poll": "<조회 경로>"}`. 지금 그런 API는 없고, 생기면 그 티켓이 오류 계약표에 행을 더한다.
- **`AiBudgetExceeded` 429는 `Rejected`**(M17 `UsageLimitExceeded` 의 하위 — 같은 갈래, `Retry-After` 는 창 끝까지): 같은 결산 주기 안에서는 다시 해도 같다. 예산을 넘은 규칙 실행은 지금처럼 건너뛴다(`skip` — 이번 범위의 유일한 동작). 다음 결산 주기에 다시 돌리는 정책(`next_period`)과 그것을 고르는 규칙 필드(`on_budget_exceeded`)는 후속이다 — 워커가 `Rejected`를 재시도로 바꾸지 않는다.

**설정 오류는 갈래 밖이다** — `KitConfigError(django.core.exceptions.ImproperlyConfigured)`. 배포 설정·선언이 틀려 생긴다. 고칠 사람은 호출자가 아니라 배포자다. 시작 검사가 잡고, 검사를 건너뛴 프로세스에서는 실행 중 같은 오류가 난다. `KitError`를 상속하지 않는다(호출자 응답 계약에 들어가지 않는다). M0.1의 경계 오류는 모두 여기다.

| 설정 오류(M0.1·이 절) | 어디서 나나 | 시작 검사 | HTTP | MCP `tools/call` | Outbox | `JobRun` | CLI |
|---|---|---|---|---|---|---|---|
| `SlotMisconfigured` 아래 `UnknownSlot`·`UnknownKey`(+`KeyError`)·`UnknownAdapter`·`UnknownAccount`·`SlotEmpty`·`AdapterImportError`·`AdapterMismatch`·`SlotTenantRequired`·`BindingNotAllowed`(DB 행이 허용 밖 계정, 보안 기록) | 설정·DB 바인딩·`ROUTES`가 부른 이름 | 오류 | 500 `internal_error`(내용 없음) + 운영 알림 | 도구 실행 중이면 지금 그대로 `isError` `internal_error`(감사 `tool_error`) + 운영 알림, 도구 실행 밖(디스패치 전)이면 JSON-RPC `-32603` | 곧바로 `dead` + 운영 알림(C2) | `failed` + 운영 알림 | 종료 코드 1, 메시지에 원인(비밀 없음) |
| `DemoModeViolation`·`FakeNotAllowed`(M0.1 ⑤ 정책) | 해석 때 언제나 | 오류(`kit_core.E111`) | 같음 — 403이 아니다(호출자가 고칠 수 없다) | 같음 | 같음 | 같음 | 같음 |
| `RegistryConflict`(+`ValueError`)·봉인 뒤 등록·전이표·운영 설정·구독 선언 오류 | 앱 적재·`override` | 오류 | (요청 중에는 나지 않는다 — 봉인) | — | — | — | — |

설정 오류가 **사람의 입력**에서 날 때는 그 입구가 바꿔 답한다: `bind()`(`kit_slots bind`·관리 화면)는 `UnknownAdapter`·`UnknownAccount`·`AdapterMismatch`·`FakeNotAllowed`·`DemoModeViolation`을 `Rejected`(`invalid_binding`, `fields={"adapter"|"account": [<원래 code>]}`)로, 허용 밖 계정은 `AccountNotAllowed`(`NotPermitted`, 403, `security`)로 답한다. M0.1 표의 `AccountNotAllowed`는 이 `bind()` 입구의 이름이고, 해석·기록 해석에서 같은 상황은 `BindingNotAllowed`(설정 오류)다.

**공개 경계의 설정 오류 처리** — 변환기(`as_kit_error`)는 `KitError`만 갈래로 바꾼다. 설정 오류는 공개 경계(HTTP 응답 처리기·MCP 도구 실행·워커·CLI)마다 **따로 포착**해 ① 응답에서 내용을 지우고(클래스 이름·메시지·비밀 없음 — `internal_error`만), ② 운영 로그에 원래 클래스·메시지를 남기고, ③ 운영 알림을 낸다. MCP는 지금 동작(도구 안 예외 → `isError` `internal_error`)을 그대로 두고 `-32603`으로 바꾸지 않는다. 시험은 입구마다 따로: 해석(HTTP·MCP·워커·CLI 넷 — 같은 `UnknownAdapter`가 각 경계 답이 됨), 기록 재조회(`resolve_recorded`의 `BindingNotAllowed` → 워커 `unknown` 유지 + 알림), `bind()` 매핑(원래 클래스마다 `invalid_binding`의 `fields` 값 하나씩 — 원래 클래스가 응답으로 새지 않음).

**공개 조회 매핑** — 「이름 → 값」 조회가 실패할 때 갈래는 **그 이름이 어디서 왔나**로 정한다.

| 이름 출처 | 오류 | HTTP | MCP | 워커 | CLI |
|---|---|---|---|---|---|
| 설정·DB 바인딩·선언(`ROUTES`가 부르는 제공자, 바인딩의 어댑터, 등록된 topic) | 설정 오류(`UnknownKey`·`UnknownAdapter`·`UnknownEntry`) | 500 `internal_error` | 도구 안 `isError` `internal_error`, 밖 `-32603` | `dead`/`failed` + 알림 | 종료 1 |
| 요청(경로·인자·본문이 준 이름 — 소셜 제공자 `UnknownProvider`, AI 동작 `UnknownAction`, 시트 키, 작업 키) | `NotFound`(지금 `LookupError` 상속은 유지) | 404 `not_found`(지금 code가 있으면 그것) | 도구 이름이 없으면 JSON-RPC `-32602`(지금 그대로), 도구 안의 조회는 `isError` `not_found` | — | 종료 1 |

`Registry.get(key)`는 이름 출처를 모른다 — 키트 조회 함수(`find`·`get`·`registered`)가 지금처럼 `None`을 돌려주고, 부른 쪽이 위 표대로 바꾼다. `Registry.require(key)`는 `UnknownEntry`(설정 오류)다.

**공개 경계 계약** — 같은 오류도 경계마다 답이 다를 수 있다. 계약의 단위는 클래스가 아니라 **(경계, code, HTTP 상태)** 이고, 행마다 본문 모양·머리·보안 기록·감사를 적는다. `spec/modules/core.md` 「오류 계약표」가 정본이다.

| 칸 | 내용 |
|---|---|
| 경계 | `http`(키트 JSON 응답), `oauth`(RFC 6749/6750 본문 `{"error","error_description"}` — authlib), `mcp-transport`(HTTP 상태 + JSON-RPC 오류), `mcp-tool`(`isError` 결과), `webhook`(받기 응답), `worker`(Outbox·`JobRun` 결과), `cli`, `sheets-row`(줄 오류) |
| code·상태 | 경계 안에서 (code, 상태) 쌍은 한 클래스(와 그 하위)만 낸다 |
| 머리 | 예: `invalid_token` 401 → `WWW-Authenticate: Bearer error="invalid_token", resource_metadata="…"`, `Transient` → `Retry-After` |
| 보안·감사 | `security`(신호 `kit_error_answered` 보안 기록), MCP 감사 결과(`tool_error`·`denied`), 웹훅 보안 기록 |
| `extra` | 공개 `extra` 키(예: `feature_unavailable`의 `module`, `AiBudgetExceeded`의 `rule`·`window`(예산 기간)·`ai_run` id, `UsageLimitExceeded`의 `rule`·`window`, `TenantMismatch`의 출처 이름 — 값 없음) |

**같은 code를 여러 클래스가 쓰는 예외는 하나뿐이다**: `invalid_token`. 공유 허용은 **클래스 쌍** (`InvalidResetToken`, `InvalidToken`)으로 선언하고, 계약표 행은 세 튜플이다 — (`http`, 400, `InvalidResetToken` — `Rejected`, 본문만), (`http`, 401, `InvalidToken` — 자원 서버, `WWW-Authenticate`·보안 기록), (`mcp-transport`, 401, `InvalidToken` — MCP 전송, `WWW-Authenticate`(`resource_metadata`)·보안 기록). 경계 벡터 셋이 각 튜플의 상태·본문·머리·보안 기록을 따로 검사한다. 그 밖에 code 하나를 두 클래스가 선언하면 시작 검사 오류다 — 하위 클래스가 물려받는 것은 선언이 아니다. 그래서 auth `TenantRequired`(`tenant_required` 400)는 `NoTenantContext` 하위로 옮겨 선언을 하나로 만든다(응답은 같다). M0.1 Slot의 `TenantRequired`는 설정 오류라 code가 없다(이름 겹침을 피해 `SlotTenantRequired`로 부른다).

**변환은 한 곳** — `core/errors.py`의 함수만 갈래를 읽는다. 다른 코드가 `isinstance(…, Transient)`로 동작을 고르지 않는다.

| 함수 | 쓰는 곳 | 하는 일 |
|---|---|---|
| `as_kit_error(exc) -> KitError \| None` | 아래 둘, MCP 도구 실행, ninja 어댑터 | `KitError`는 그대로. Django `ValidationError` → `Rejected`(`code=invalid_args`, `message_dict`를 `fields`로), Django `PermissionDenied` → `NotPermitted`, `Http404` → `NotFound`. 그 밖은 `None`(내부 오류). **pydantic 인자 오류는 여기서 바꾸지 않는다** — MCP 인자 파싱은 전송 오류(아래 입구 표) |
| `http_answer(request, error)` | `TenantMiddleware.process_exception`·미들웨어 자체 거부, 키트 ninja 라우터의 예외 처리기, auth 자원 서버 | 상태·본문 + `error.headers()`(`WWW-Authenticate`·`Retry-After`). 신호 `kit_error_answered`(보안 기록) 그대로. 미들웨어는 `KitError`만 바꾼다 — 고객 뷰의 `Http404`·`PermissionDenied`는 Django 기본 처리에 남긴다. 키트 ninja 라우터만 Django 예외도 변환한다 |
| `tool_result(error)` | MCP `tools/call` 실행 | `isError` 결과 `{code, message, fields}`(+공개 `extra`), 감사 결과는 갈래가 아니라 클래스의 `audit`(기본 `tool_error`, `NotPermitted`·`ConfirmRejected`는 `denied`) |
| `worker_outcome(exc, *, phase) -> Outcome` | Outbox 워커, `kit_jobs` 실행기, 구독 배달(⑤) | 아래 표. `phase` ∈ `send`·`run` — `lookup` 단계 예외는 바꾸지 않는다(아래) |
| `cli_exit(exc)` | 키트 관리 명령 | `KitError` → `CommandError`(메시지·code, 종료 1), 설정 오류 → 종료 1 |

**워커 결과** — Outbox는 처리 단계마다 다르다(지금 `Retry`·`GiveUp`·`Uncertain`과 notify `TemporaryError`·`PermanentError`·`UncertainError`의 동작을 그대로 옮긴다). **「조회 대기」는 새 상태를 만들지 않는다** — 지금 코드가 구별하는 것은 「다시 집힘」(`sending` 행의 임대 만료 회수 — `claim`의 `reclaimed`) 하나이고, 그 행만 `lookup`부터 한다. `pending`으로 돌아간 행(재시도)은 구별하지 않는다. 이 구별을 호환 벡터 둘로 고정한다: 만료 회수 → `lookup` 1회 뒤 결과대로, 재시도 대기 행 → `lookup` 0회·`send`.

| 단계 · 예외 | Outbox 행 | 처리기 콜백 | `Message`(notify 처리기) | 대체 발송 | 알림 |
|---|---|---|---|---|---|
| `send` · `Transient`·그 밖의 예외(버그) | 재시도 간격대로 `pending`(`due_at`), 다 차면 `dead` | 다 찼을 때만 `failed(row, error)` | 재시도 중 `sending` 유지, 다 차면 `failed` | 다 찬 뒤(최종 실패)만 | 다 차면 |
| `send` · `Rejected`·`NotFound`·`Conflict`·`NotPermitted` | 곧바로 `dead`(C1) | `failed(row, error)` | `failed` | 됨(최종 실패) | `NotPermitted`면 보안 기록 |
| `send` · `NeedsHuman` | `unknown` | `failed(row, "needs_human:<code>")` — 지금 `Uncertain`과 같은 호출(처리기가 `Message`를 `unknown`으로) | `unknown` | **금지**(최종 실패가 아니다) | 운영 알림 |
| `lookup`(재집기 뒤 재조회 — `Seen`) · `DONE` | `done` | 없음 | `accepted` 이후 그대로 | — | — |
| `lookup` · `NOT_FOUND`(닿지 않음) | 같은 임대로 `send` | — | — | — | — |
| `lookup` · `UNKNOWN`(조회 능력 없음·모름) | `unknown` | `failed(row, …)` | `unknown` | 금지 | 운영 알림 |
| `lookup` · 예외(일시 조회 실패 포함, 갈래 무관) | **지금 그대로**: 워커의 처리기 예외 길 → `_retry`(pending·`due_at`, 다 차면 `dead`). 다음 집기는 pending을 새 행으로 보므로 재조회 없이 `send`한다 — 기존 결함 E1, 이 절에서 바꾸지 않는다 | 다 차면 `failed` | 재시도 중 `sending`, 다 차면 `failed` | 다 찬 뒤 | 다 차면 |
| 설정 오류 · `send` 단계 | `dead`(C2) | `failed` | `failed` | 금지 | 운영 알림 |

`JobRun`: `Rejected`·`NotFound`·`Conflict`·`NotPermitted` → `failed`(재시도 없음, `NotPermitted`는 보안 기록), `NeedsHuman` → `failed`·`error=needs_human:<code>`·운영 알림, `Transient`·버그 → `retries` 안에서 다시(지금처럼), 설정 오류 → `failed` + 알림. 콜백 `failed`가 다시 예외를 내면 행 상태는 위 표대로 두고 예외를 운영 로그에 남긴다(콜백 실패가 재시도를 부르지 않는다).

**오류 규칙의 입구** — 키트가 오류를 바깥으로 내보내는 길마다 계약표 행이 있고, 입구마다 시험한다.

| 입구 | 지금 코드 | 바꾼 뒤(계약) |
|---|---|---|
| 키트 뷰·ninja 라우터의 예외 | `KitError.response()`·`process_exception` | `http_answer` — 상태·본문·머리·보안 기록 그대로 |
| `TenantMiddleware` 자체 거부(`tenant_mismatch` 400 security·`tenant_forbidden` 403 security·`tenant_required` 400) | 미들웨어가 직접 응답 | `http_answer`(같은 함수) — 보안 속성·`extra`(출처 이름) 보존 벡터 |
| auth 자원 서버 Bearer 거부 | `auth/resource.py` `InvalidToken.response()` | `http_answer` + `InvalidToken.headers()` — `WWW-Authenticate`(`resource_metadata`)·보안 기록 보존 |
| OAuth 엔드포인트(`/oauth/*`) | authlib `OAuth2Error`(`invalid_target` 등), CIMD `CimdRejected` → `invalid_client_metadata` | 경계 `oauth` — RFC 본문·상태 그대로(키트 오류 형식으로 바꾸지 않는다). 계약표에 code만 등록 |
| MCP 전송(`mcp/http.py`) | 401 `unauthenticated`+`WWW-Authenticate`, 403 `origin_forbidden`, 405·413 빈 본문, 202, JSON-RPC 형식 오류 | 경계 `mcp-transport` — 그대로. 토큰에 스코프가 없으면 `ScopeChallenge` — 도구 결과가 아니라 403 `WWW-Authenticate: Bearer error="insufficient_scope"` challenge. 토큰에는 있고 역할만 막으면 챌린지 없이 HTTP 200 의 도구 오류(`isError`, `insufficient_scope`) — `spec/modules/mcp.md` 「스코프」 |
| MCP 인자 파싱(pydantic) | JSON-RPC 오류 `-32602` | 그대로(`isError`로 바꾸지 않는다) — `as_kit_error`가 pydantic을 다루지 않는 까닭 |
| MCP 도구 실행 오류 | `ToolError`·`KitError` → `isError`, `ConfirmRejected` → 감사 `denied` | `tool_result` — `ToolError` 없앰(C3), `ConfirmRejected`의 `invalid_confirm_token`·감사 `denied`·기록 보존 |
| 결과 웹훅 받기(`notify/webhooks.py`) | 직접 `error_response`: `invalid_signature` 401(보안 기록)·`not_found` 404·`invalid_args` 400 | 경계 `webhook` — 그대로, 계약표에 등록(직접 응답도 계약표 밖 code를 쓰면 시험 실패) |
| Outbox·`kit_jobs`·구독 배달 | 모듈마다 예외 | `worker_outcome`(위 표) |
| 준비 검사 `readyz`(`core.http.health_router`) | 직접 `JsonResponse({"status": "unavailable", "checks": …}, status=503)` | 경계 `probe` — 비표준 본문 그대로(키트 오류 형식이 아니다). 계약표에 「비표준」 행으로 등록하고 벡터(200·503 본문 모양) |
| OAuth authorize 리다이렉트 오류 | authlib가 `redirect_uri?error=…&state=…`로 302(본문 없음), 리다이렉트 주소를 못 믿을 때만 본문 오류 | 경계 `oauth-redirect` — 그대로. 계약표에 code만 등록, 벡터는 `Location`의 `error`·`state`와 「주소 못 믿음 → 본문 400」 |
| 엑셀 가져오기 줄 오류 | `CellError`·`RowError` | 경계 `sheets-row` — `CellError`는 `Rejected` 하위, 줄 오류 목록 모양 그대로 |
| 관리 명령 | 명령마다 | `cli_exit` |

**비표준 오류 응답의 예외 규칙** — 키트 오류 형식(M0 「오류 형식」)이 아닌 응답은 위 표의 `oauth`·`oauth-redirect`·`mcp-transport`(빈 본문 405·413)·`probe` 넷뿐이다. 넷은 계약표에 경계 이름으로 「비표준」 표시를 달고 행마다 벡터를 둔다. 새 비표준 응답은 이 목록에 경계를 더하는 티켓만 만들 수 있다 — 계약 대조 시험(아래 ③)이 목록 밖 비표준 직접 응답을 실패로 본다.

**지금 오류를 갈래에 놓는 표** (code·상태는 그대로 — 기존 시험과 `spec/` 오류표가 그대로 맞는다)

| 갈래 | 지금 클래스·직접 응답(`code` 상태) |
|---|---|
| `Rejected` | `InvalidArgs`(invalid_args 400), notify `Unencodable`(unencodable_char 400, `fields.body`)·`TooLong`(message_too_long 400, `fields.body`), `InvalidFilter`(400), `InvalidCursor`(400), `NoTenantContext`(tenant_required 400)·auth `TenantRequired`(→ `NoTenantContext` 하위)·`CrossTenantReference`(400), `FeatureUnavailable`(501, `module`), `ConfirmRejected`(invalid_confirm_token 400, 감사 `denied`), `InvalidResetToken`(invalid_token 400 — 예외 행), `AmbiguousCredentials`(400), `SocialLoginFailed`(400), `PromptVariableMissing`(400), `AiRefused`(422), `AiBudgetExceeded`(429, `extra`)·`UsageLimitExceeded`(429, `Retry-After`, `extra` — M17), `FileTooLarge`(413), `TooManyRows`(413), `InvalidFile`(400), `ImportInvalid`(400), sheets `CellError`, MCP `ToolError(code, message)` → 없애고 `Rejected(code=…)`(동적 code는 계약표에 선언한 것만), 웹훅 직접 `invalid_args` 400 |
| `NotFound` | `NotFound`(404), `UnknownProvider`(404), `UnknownAction`(→ `NotFound` + `LookupError`), 웹훅 직접 `not_found` 404 |
| `Conflict` | `ProposalConflict`(409), `CallNotQueued`(409), `MessageNotQueued`(409), `ImportState`(409), `AlreadyImported`(409), `RevalidationFailed`(409), `IdentityInUse`(409), `LastIdentity`(409), 새 `IllegalTransition`·`LeaseLost`(②) |
| `NotPermitted` | `Unauthenticated`(401), `InvalidToken`(invalid_token 401 + `WWW-Authenticate`, 예외 행), `InvalidCredentials`(401), `ReauthRequired`(401), `IdentityNotLinked`(401), `LoginLocked`(429), `InsufficientScope`(403, security), `TenantMismatch`(tenant_mismatch **400**, security — 지금 `TenantError` 아래였던 것을 옮기되 상태·보안 속성 그대로), `TenantForbidden`(403, security), `RoleProtected`(403), `SelfApproval`(403), `SessionRequired`(403), `RuleScopeExceedsOwner`(403), MCP 전송 `origin_forbidden`(403), 웹훅 `invalid_signature`(401, 보안 기록), M0.1 `bind()`의 `AccountNotAllowed`(403, security) |
| `NeedsHuman` | Outbox `Uncertain` → 없애고 `NeedsHuman`, notify `UncertainError` → 같음, `AiNotConfigured`(500), `PromptMissing`(500) |
| `Transient` | Outbox `Retry` → 없애고 `Transient`, notify `TemporaryError` → 같음, `AiUnavailable`(503), auth `OutboundFailed`·AI `ProviderError`(응답 없음·5xx·429) → ③ `OutboundFailed`(효과 확실성은 ③) |
| (Outbox `GiveUp`·notify `PermanentError`) | 없애고 `Rejected` — 「다시 보내도 소용없음」이 곧 `Rejected`의 뜻 |
| 갈래 밖(그대로) | `perm.check`의 `Denied(reason)`(예외가 아닌 판단 결과 — `require`가 `InsufficientScope`로), 내부 제어 예외 `_Violation`·`_Lost`·`_Rejected`·`SimulatedCrash`(밖으로 나가지 않음 — 나가면 시험 실패), authlib `OAuth2Error`(경계 `oauth`) |

**불변식·검사**: ① 키트 코드는 `Http404`·`PermissionDenied`를 올리지 않는다(ruff `TID251` banned-api) — `NotFound`·`NotPermitted`를 쓴다. ② `KitError` 하위 클래스는 갈래 여섯 중 하나의 하위다(시험이 모든 하위 클래스를 훑는다). ③ **계약 대조 시험**은 선언 code 집합만 비교하지 않는다 — (a) 모든 `KitError` 하위 클래스, (b) `error_response(...)`·`JsonResponse(status=4xx/5xx)` 직접 응답 자리(AST로 모아 code 리터럴을 뽑는다 — 리터럴이 아니면 실패), (c) 동적 code(`Rejected(code=…)`에 변수)를 계약표와 대조하고, (d) 계약표 행마다 호환 벡터(상태·본문·머리·보안 기록·감사·공개 `extra`)가 하나 이상 있어야 한다. ④ code 공유는 계약표의 「공유 허용」 칸(`invalid_token` 클래스 쌍만)에 있을 때만. ⑤ **직접 응답 래퍼**: (b)의 직접 응답 자리에는 상태를 인자로 받는 래퍼(`mcp.http._json(body, status)`, OAuth 응답 래퍼)도 들어간다. 래퍼는 계약표의 「래퍼」 칸에 이름·모듈로 등록하고, 검사기는 래퍼를 **정의한 모듈 밖**에서 부르는 것을 금지하며(생산 위치 고정), 모듈 안의 호출마다 상태가 리터럴이거나 등록한 상수 집합(예: `_json`의 200·400·401·403)의 이름이어야 한다 — 변수·식이면 실패. 부정 시험: 래퍼를 다른 모듈에서 부름, 상태에 변수, 등록 안 한 래퍼(`JsonResponse`를 감싼 새 함수) — 모두 잡힘.

#### ② 상태 전이표 — `sandcorp_kit.core.transitions`

**범위**: 대상은 넷 — `ImportJob`·`JobRun`·`AiRun`·`Outbox`. 전이표는 지금 흩어진 상태 쓰기를 **한 자리로 모으는 얇은 층**이다. 간선 이름과 허용 출발 상태를 선언하고, 상태 쓰기 하나하나를 「지금 그 코드가 쓰는 조건 그대로」의 조건부 UPDATE로 바꾼다. **임대 의미는 바꾸지 않는다** — 임대 열 이름(`locked_until`), 주인 표지(`attempts`), 임대 길이, 만료 회수 식, `attempts`의 재시도 횟수 뜻은 지금 헬퍼(`core/worker.py` `claim`·`_mine`, `jobs/runner.py` `claim`·`_mine`, `sheets/importing.py` `_claim`)가 그대로 소유한다. 헬퍼는 상태 칸만 전이표로 쓴다. 임대 코드를 한 벌로 합치는 일은 이 절 밖이다(아래 「후속」).

```python
IMPORT = StateMachine(
    ImportJob, field="status", error=ImportState,          # 전이 불가 때 올릴 Conflict 하위(지금 code 유지)
    kinds={"uploaded": OPEN, "validated": OPEN, "committing": LEASED,
           "committed": DONE, "failed": FAILED, "expired": FAILED},
    initial={"validated"},                                  # upload()의 force_insert — 지금 코드가 만드는 유일한 상태
    edges={
        "commit":   Edge({"uploaded", "validated", "committing"}, "committing",   # committing은 임대 만료일 때만 —
                         where=~Q(status="committing") | Q(locked_until__isnull=True) | Q(locked_until__lte=NOW)),  # 지금 _claim 식
        "finish":   Edge(ANY, "committed"),     # 지금 job.save() 그대로 — PK만, 상태 조건 없음(E3 #82)
        "revert":   Edge(ANY, "validated"),     # 지금 _release(save(update_fields)) 그대로 — PK만(E3 #82)
        "fail":     Edge(ANY, "failed"),        # 같음
        "expire":   Edge(ANY, "expired"),       # purge_expired — 읽은 값이 uploaded·validated일 때만 부른다, PK 저장 그대로
    },
)
```

| 규약 | 내용 |
|---|---|
| 분류 `kinds` | 상태마다 하나: `OPEN`(기다림)·`LEASED`(임대 중 처리)·`DONE`(정상 끝 — 성공·취소·건너뜀)·`FAILED`(실패 끝 — 오류·만료)·`NEEDS_HUMAN`(사람 확인 대기). **빠짐없이** — `set(kinds) == set(Model.Status)`가 아니면 시작 검사 오류. 끝 상태(`DONE`·`FAILED`·`NEEDS_HUMAN`)에서 나가는 간선은 `manual=True`(관리 명령만 쓰는 간선, Outbox `requeue`)가 아니면 선언 오류 — `from_=ANY` 간선은 이 검사에서 「출발 상태를 정하지 않음」으로 보고 따로 표시한다(`as_table`의 `"from": "*"`) |
| 간선 `Edge(from_, to, *, where=None, manual=False)` | 이름이 있고 **도착 상태는 하나**다 — 여러 도착 상태로 끝나는 쓰기는 도착 상태마다 간선을 둔다(`JobRun` `close_ok`·`close_failed`, `AiRun` `settle_ok`·`settle_refused`·`settle_error`). `from_`은 그 열거형 값의 집합이거나 `ANY` — `ANY`는 **출발 상태 조건만** 생략하고 지금 코드의 비상태 조건(`where`·`guard` — `AiRun` 정산의 `settled_at IS NULL` 등)은 그대로 둔다(지금 코드가 상태 조건 없이 저장하는 자리를 그대로 옮길 때만: `ImportJob` `finish`·`revert`·`fail`·`expire`(E3 #82), `AiRun` `settle_*`(지금 조건은 `settled_at IS NULL`뿐)). `where`는 상태 밖 적격 조건(`Q`, 시각은 자리표시 `NOW`) — **지금 코드의 식 그대로**(같은 시각·NULL 경계 벡터로 고정). 지금 코드보다 엄격한 조건을 더하지 않는다(더하면 동작 변경 — 기존 결함 이슈에서 한다). 임대 길이·주인 표지는 간선에 없다(헬퍼 소유) |
| 생성 시작 상태 `initial` | `StateMachine(…, initial={...})` — `create()`·`save(force_insert=True)`가 쓸 수 있는 상태. 지금 코드가 만드는 상태 그대로: `ImportJob` validated(`upload`), `JobRun` pending·skipped, `AiRun` pending·budget_exceeded(`reserve`), `Outbox` pending. 그 밖의 상태로 만들면 검사기·실행 중 거부 |
| `can(current, edge)` / `check(current, edge)` | 순수(DB 없음). `check`는 안 되면 `error`(기본 `IllegalTransition(Conflict)`, `extra={current, edge}`) |
| `transition(qs, pk, edge, *, guard=None, **fields) -> int` | 조건부 `UPDATE … SET <field>=to, **fields WHERE pk [AND <field> IN from_] AND where AND guard`(`ANY`면 괄호 안 조건 없음) → **바뀐 행 수만** 돌려준다. `guard`는 부른 헬퍼가 지금 쓰는 조건 그대로(`Outbox`·`JobRun` `_mine` = `status=<임대 상태> AND attempts=<집을 때 값>`, `AiRun` 정산 = `settled_at IS NULL`) — 전이표는 주인 조건을 만들거나 바꾸지 않는다. `fields`는 상태 칸 밖(`locked_until`·`due_at`·`finished_at`·`last_error`·`error`·`output`·`settled_at` 등) — 지금 헬퍼가 함께 쓰던 칸 그대로. 테넌트 행은 `scoped_update`(M0 쓰기 검증). `transition_or_raise`는 0행이면 다시 읽어 `NotFound`·`error`를 올린다 |
| `RETURNING`을 쓰지 않는다 | 결과는 행 수뿐이다. 직전 상태·기한이 필요한 헬퍼(Outbox `claim`의 「다시 집힘」 판정, `JobRun` `claim`)는 지금처럼 **잠금 조회**로 읽는다 — PostgreSQL·MySQL(8.0+)은 `SELECT … FOR UPDATE SKIP LOCKED`(지금 정렬 그대로) 뒤 행마다 `transition(…, guard=Q(status=<읽은 값>, attempts=<읽은 값>))`. 잠금 아래이므로 `guard`는 늘 참이고 결과는 지금과 같다 |
| SQLite 지원 범위 | SQLite는 **개발·단위 시험 전용**이다(M0 DB 지원표 그대로 — 운영 지원 DB가 아니다). 행 잠금이 없고 읽은 뒤 쓰기 잠금으로 올릴 때 `SQLITE_BUSY`/`database is locked`로 끝날 수 있으므로, 이 절은 SQLite에서 경합 결과를 약속하지 않는다 — 재시도·쓰기 직렬화를 넣지 않는다(지금 코드도 없다). 경합 시험(두 연결 같은 행 → 하나만)은 **PostgreSQL·MySQL에서만** 돈다. SQLite에서는 한 연결의 순차 시험(guard 어긋남 → 0행, 표 밖 전이 거부)만 돈다 |
| `as_table() -> dict` | `{"model", "field", "kinds", "initial", "edges": {이름: {"from", "to", "manual"}}}`. `spec/vectors/<모듈>/transitions.json`으로 내보내 시험이 같음을 확인하고 Spring이 같은 벡터를 쓴다 |

전이표는 순수하다 — 이벤트·신호·감사는 전이를 부른 서비스 함수가 지금 자리·순서 그대로 낸다.

**임대 — 바꾸지 않고 적어 둔다** (호환 벡터로 찍는다)

| 모델 | 임대 열 | 주인 표지 | 길이 | 다시 집는 조건 | `now` 획득 |
|---|---|---|---|---|---|
| `Outbox` | `locked_until` | `_mine`: `status=sending AND attempts=<집을 때>` — `locked_until`은 보지 않는다 | `outbox.LEASE` 5분 | `sending AND locked_until < now` | 묶음 집기 때 한 번(`at`), 묶음의 행 모두 `at + LEASE` |
| `JobRun` | `locked_until` | `_mine`: `status=running AND attempts=<집을 때>` | 본문이 있는 등록 작업은 `LEASE_MARGIN`(60초) `+ job.timeout`, 본문 없는 부모 행(하위 만들기)·미등록 작업은 `LEASE_MARGIN`만(`runner.claim`의 `job.timeout if body and job`) | `running AND locked_until < now`, 재시도 대기는 `pending AND locked_until > now`면 안 집음, 부모 무임대 대기(`running AND locked_until IS NULL`)는 회수 안 됨 | 집기 때 |
| `ImportJob` | `locked_until` | 없음 — `_claim`의 행 잠금 트랜잭션 안에서만 확인, 확정 끝 쓰기(`job.save()`)는 주인 검사 없음 | `COMMIT_LEASE` 10분 | `committing AND (locked_until IS NULL OR <= now)` | 잡기 때 |
| `AiRun` | 임대 없음 | — | — | 만료 신호 구독자(M17 합침)가 기한 지난 `pending`을 `error`로 | — |

지금 동작 그대로 두는 것(기존 결함은 끝의 「기존 결함」 E2 #81·E3 #82): 묶음의 `now`는 한 번만 얻고 행을 차례로 처리하므로, 뒤쪽 행은 임대가 끝난 뒤에 보낼 수 있고 보내기 전 재확인이 없다. `_mine`은 마감을 보지 않으므로 만료 뒤에도 아무도 다시 집지 않았으면 늦은 주인이 쓴다. 이 절은 이것을 바꾸지 않는다 — 만료 경계(정각·1ms 뒤) 벡터로 지금 결과를 찍어 둔다.

**옮길 전이표** — 상태 열거는 지금 모델 그대로다(빠짐 없음은 시작 검사가 본다). 아래 간선이 지금 코드의 상태 쓰기 **전부**다.

| 모델 | 상태(분류) | 간선(`guard` · 수동) | 지금 쓰는 자리 |
|---|---|---|---|
| `Outbox` | pending(OPEN)·sending(LEASED)·done(DONE)·dead(FAILED)·unknown(NEEDS_HUMAN) | `pick` pending(`due_at <= NOW`)·sending(`locked_until < NOW`) → sending(`attempts+1`, `locked_until`) — 헬퍼 `claim`, guard는 읽은 상태·`attempts` / `finish` sending → done / `retry` sending → pending(`due_at`, `locked_until=None`) / `give_up` sending → dead(처리기 없음·재시도 다 참·`Rejected`) / `uncertain` sending → unknown — 넷 모두 guard `_mine` / `requeue` dead·unknown → pending(**수동**, 새로 — 아래) | `core/worker.py` `claim`·`_retry`·`_finish` |
| `JobRun` | pending(OPEN)·running(LEASED)·ok·skipped(DONE)·failed·timeout(FAILED) | 생성 pending·skipped(놓친 회차 `plan`) / `start` pending(재시도 대기 아님)·running(만료) → running — 헬퍼 `claim` / `retry` running → pending(`locked_until=now+RETRY_DELAY`) / `ok`·`fail`·`timeout` running → 끝 — guard `_mine` / `close_ok`·`close_failed` 부모 running(`locked_until IS NULL`) → ok·failed(`settle` — 도착 상태별 간선 둘) / `cancel` pending → skipped(호출 취소, 0행이면 `CallNotQueued`). 부모의 무임대 대기(`_fan_out`의 `locked_until=None`)는 상태 쓰기가 아니다(임대 칸 — 헬퍼 소유) | `jobs/runner.py`·`jobs/calls.py` |
| `ImportJob` | 위 예 | 생성 validated(`upload`의 `force_insert` — `initial`) / `commit`(헬퍼 `_claim` 행 잠금 안) / `finish`(`ANY` — 지금 `job.save()` PK 저장 그대로) / `revert`·`fail`(`ANY` — `_release`의 PK 저장 그대로) / `expire`(`ANY`) — `purge_expired`가 보관 기간 지난 uploaded·validated를 expired로 바꾸며 내용을 지운다. committed·failed·expired 행은 **상태를 바꾸지 않고** 내용만 지운다. committing 행은 건너뛴다 | `sheets/importing.py` |
| `AiRun` | pending(OPEN)·ok(DONE)·refused·error·budget_exceeded(FAILED) | 생성 pending·budget_exceeded(`reserve`) / `settle_ok`·`settle_refused`·`settle_error`(`ANY`, guard `settled_at IS NULL` — 지금 `settle`의 조건 그대로, 상태 조건 없음) / 만료 신호 구독자(M5 「M17 합침」 — 예전 `settle_stale`)가 `settle_error`를 부른다 | `ai/budget.py` |

**Outbox `requeue`(수동 간선, 새로 — `kit_outbox requeue <id>`)**: dead·unknown → pending, `due_at=now`, `locked_until=None`, `finished_at=None`. **`attempts`는 되돌리지 않는다** — 주인 표지가 `attempts`이므로 0으로 돌리면 늦은 옛 워커의 `_mine`이 다시 맞는다(ABA). 재시도 몫은 `max_attempts = attempts + MAX_ATTEMPTS`로 늘린다. 재큐는 함수 `outbox.requeue(row_id, *, actor)` 하나가 소유하고 `kit_outbox requeue`·`kit_events requeue`(⑤) 둘 다 이것만 부른다. **topic별 재큐 적격 훅**: `outbox.requeue_check(topic)(fn)`로 topic마다 검사 함수 `fn(row) -> None`을 하나 등록할 수 있고(겹치면 설정 오류), `requeue`는 간선을 쓰기 **전에** 그 topic의 훅을 부른다 — 훅이 `Rejected`를 올리면 행은 dead·unknown 그대로이고 명령은 거부를 보인다. 훅이 없는 topic은 상태 조건만 본다. `core.event` 훅은 Y17이 등록한다(수신 기한 — ⑤). 시험: 재큐 뒤 옛 `attempts` 값의 쓰기 0행, 재큐 뒤 재시도 횟수가 `MAX_ATTEMPTS`만큼, 훅이 거부한 행 → 상태·`attempts` 불변, 같은 행을 `kit_outbox requeue`·`kit_events requeue`로 → 같은 결과.

**Message 보존 계약(전이표 밖)** — `Message`는 이번 대상이 아니다. 지금 `SendHandler`·`StatusHandler` 동작을 호환 벡터(`spec/vectors/core/compat/notify-message/`)로 찍고 ①의 워커 오류 이전 뒤에도 같게 둔다: `send`는 queued·sending만 처리해 sending(`attempts+1`) / 일시 오류 → queued로 되돌리고 Outbox 재시도 / 영구 오류 → failed(신호 `message_failed`·대체 발송) 뒤 Outbox dead / 불확실 → Outbox unknown → `failed()`가 `Message` unknown(대체 발송 없음) / `lookup`은 accepted·delivered·cancelled면 DONE, 조회 능력 없으면 UNKNOWN, 없으면 NOT_FOUND, 있으면 accepted / `failed()`는 끝·failed면 그대로, Outbox unknown이면 unknown, 아니면 failed(+대체 발송).

**후속(전이표 적용 후보)** — 이번에 옮기지 않는다. 지금 상태 쓰기를 그대로 두고 검사기 대상도 아니다: `Proposal`(`ai/queue.py`, `lease_until`·`version`), `RuleRun`(`ai/rules.py`, `lease_until`·`fire`의 skipped), `Message`(위 보존 계약), `Payment`(M9 — K26이 정한다). 임대 한 벌 합치기(이름 `lease_until`/`locked_until` 통일, 주인 표지를 재시도 횟수와 분리, 마감 확인, 재집기 정보)도 후속이다.

**전이 규칙의 입구** — 상태를 바꾸는 길마다 전이표를 거친다. 「입구마다 시험」은 그 입구로 표에 없는 전이를 시도하면 거부되고, 경합하면 하나만 이기고, guard가 어긋나면 0행인 것이다.

| 모델 | 상태를 바꾸는 입구 |
|---|---|
| `Outbox` | 워커 집기(새 행·만료 임대), 처리 결과(① 워커 결과 표), `lookup` 결과, `kit_outbox requeue` |
| `JobRun` | 워커 집기, 본문 결과(성공·오류·시간 초과), 재시도 대기, 놓친 회차 생성, 부모 집계 마감, `schedule_at` 호출 취소 |
| `ImportJob` | 업로드(생성 validated — HTTP·`kit_sheets`), 확정(HTTP), 재검증 실패·이미 확정 복귀, 확정 실패, `purge_expired`(만료 간선 + 끝 상태 행은 상태 불변을 시험) |
| `AiRun` | 한도 예약(`budget_exceeded`), 제공자 응답·거절·오류·미확정(③), 미정산 예약 정리 |

**상태 쓰기 정적 검사** `tools/check_transitions.py`(AST, `check_tenancy.py` 옆, CI·pre-commit). **보호 열**은 전이표 넷(`ImportJob`·`JobRun`·`AiRun`·`Outbox`)에서는 상태 열 하나뿐(임대 열 `locked_until`·`attempts`와 그 밖의 칸은 지금 헬퍼가 소유하므로 막지 않는다)이고, 운영 설정 두 모델(`OpsSettings`·`OpsSettingChange` — ④)에서는 모든 열이다. 대상 모델을 import하는 모듈(과 그 모델의 앱 모듈 전부)에서 보호 열에 닿을 수 있는 쓰기를 **기본 거부**:

| 막는 꼴 | 예 |
|---|---|
| 리터럴·동적 키워드 | `.update(status=…)`, `.update(**changes)`, `scoped_update(qs, **changes)`, `filter(...).update(**{f: v})` |
| 속성 쓰기 + 저장 | `obj.status = …`, `setattr(obj, name, …)`, `obj.save()`(상태 필드를 뺀 `update_fields` 리터럴만 허용 — 변수면 거부) |
| 대량 | `bulk_update(…, fields)`·`bulk_create`·`create(status=<initial 밖>)`·`get_or_create`·`update_or_create`의 `defaults` |
| 우회 | `raw()`·`connection.cursor()`·`RawSQL`·`extra()`(이미 `check_tenancy.py`가 금지 — 같은 목록), `QuerySet._update` |
| 관리 화면 | 대상 모델의 `ModelAdmin`은 상태 필드를 `readonly_fields`에 두거나 등록하지 않는다(시스템 점검 `kit_core.E121`) |

**receiver 판정** — 쓰기마다 receiver가 어느 모델인지 정한다.

| 단계 | 규칙 |
|---|---|
| QuerySet receiver | `<Model>.objects`·`_default_manager` 사슬, 한 번 대입한 지역 별칭(`qs = Outbox.objects.filter(…)`), 반환 주석이 `QuerySet[<Model>]`인 함수의 호출 결과(같은 모듈이거나 import한 이름) |
| 인스턴스 receiver(타입·생성 출처 추적) | 지역 이름의 출처를 함수 안에서 따라간다: `<Model>(…)` 생성, `<Model>.objects…get/first/last/create/get_or_create`의 결과, 해석된 QuerySet을 도는 `for x in qs`, 타입 주석이 `<Model>`인 인자·지역 변수, 반환 주석이 `<Model>`인 함수의 호출 결과(`message = _message(row)` — `_message(...) -> Message`). 다시 대입되면 마지막 대입 출처를 쓰고, 분기마다 출처가 다르면 해석 불가 |
| 대상 밖 경로(허용) | ① 다른 모델로 해석되면 통과(`Message`·`UsageCounter` 인스턴스·QuerySet 쓰기). ② receiver를 해석하지 못해도 **보호 열에 닿지 않음이 리터럴로 보이는 쓰기**는 통과 — `.update(reserved=…)`처럼 키워드가 모두 리터럴이고 보호 열 이름이 없음, `save(update_fields=[…])` 리터럴에 보호 열이 없음, 보호 열이 아닌 이름의 속성 대입. 그래서 같은 앱의 비대상 모델 쓰기(`notify/delivery.py`의 `Message`, `usage/counters.py`의 `UsageCounter`)가 상태 이전을 요구받지 않는다 |
| 거부 | 해석하지 못한 receiver에 보호 열이 닿을 수 있는 쓰기(동적 `**changes`·변수 `update_fields`·`update_fields` 없는 `save()`·보호 열 이름 대입·`setattr` 변수 이름)만. 고치는 길은 동작을 바꾸지 않는 타입 주석을 더하거나, 그 줄에 `# transitions: not-target <Model> — <사유>` 표지(검사기가 표지의 모델이 대상 밖인지 확인)를 다는 것이다 |

허용 자리는 `core/transitions.py`·`core/ops.py`, 마이그레이션(데이터 마이그레이션은 `# transitions: migration` 표지와 사유 주석이 있을 때만), 시험. 검사기 자체 시험이 위 꼴마다 부정 사례와 허용 사례를 갖고, 별칭·인자 receiver·`getattr` receiver(해석 불가 + 보호 열 → 거부)·주석으로 해석된 인스턴스·같은 앱 비대상 모델(`Message`·`UsageCounter`) 인스턴스 쓰기(통과)·다른 모델 리터럴 쓰기(통과)를 포함한다.

#### ③ 안전한 외부 HTTP(SSRF 관문) — `sandcorp_kit.core.outbound`

```python
API = "https://api.anthropic.com"
t = outbound.configured("ai.provider/anthropic/anthropic-1",           # 설정에서 발급 — 어댑터 생성 때
                        origins=[API], limits=Limits.LLM,
                        credentials=[Header("x-api-key", options["API_KEY"],
                                            to=Target(API, "POST", "/v1/messages"))])   # 비밀마다 출처·요청
reply = t.fetch("https://api.anthropic.com/v1/messages", method="POST", json=…)
public = outbound.public(limits=Limits.METADATA)                         # 바깥 입력 주소 — 자격증명 없음
```

| 규약 | 내용 |
|---|---|
| 전송기 | 호출은 문자열 `trust`가 아니라 **전송기 객체**로 한다. `outbound.public(limits)` — 주소가 바깥 입력에서 온다(CIMD `client_id`, 소셜 discovery가 알려 준 다음 주소, 앞으로 고객이 등록하는 웹훅 주소): https·443·공인 주소만, 자격증명 머리를 붙일 수 없다. `outbound.configured(name, origins, limits, credentials)` — 배포 설정에서 발급: 어댑터 `__init__(options, *, account, transport=None)`(M0.1)이 `transport`가 없으면 계정 옵션으로 만든다. `origins`는 정확한 `scheme://host:port` 집합이고 그 밖 URL은 아래 자격증명 판정(비밀이 필요한 요청 → `reason=credentials`)을 먼저 한 뒤 `OutboundRefused(reason=origin)`. 사설 주소·http는 `SANDCORP_KIT["OUTBOUND"]["ALLOW"]`에 **그 출처**가 있을 때만(같은 compose 안 issuer, 사내 LLM). 허용 목록·출처는 설정에만 있고 DB·테넌트 입력·응답 본문에서 오지 않는다 |
| 자격증명(비밀마다 대상 요청) | 비밀 하나하나가 **정확한 대상** `to=Target(origin, method, path)`(또는 `Target`들의 집합)을 갖는다 — `origin`은 `origins` 안의 하나, `path`는 정확한 경로(접두어 아님, 쿼리 제외). 전송기는 요청의 (출처, 메서드, 경로)가 그 비밀의 대상과 맞을 때만 그 비밀을 넣는다 — 같은 전송기를 쓰는 다른 요청에는 넣지 않는다(소셜: `client_secret`은 토큰 요청에만, 사용자 정보 요청에는 bearer만). 넣는 자리는 셋: ① 머리(`Header("x-api-key", 값)`), ② 폼·본문 칸(`FormField("client_secret", 값)` — 소셜 `_exchange`의 토큰 교환처럼 비밀이 본문에 들어가는 요청), ③ 요청마다 다른 서명(`Signer(fn)` — `fn(method, path, body) -> 머리`; 솔라피 `_call`의 HMAC처럼 시각·nonce가 들어가는 서명은 전송기가 보낼 때 부른다). 런타임에 얻은 사용자 토큰(소셜 `_fetch_profile`의 액세스 토큰)은 배포 비밀이 아니므로 `fetch(…, bearer=token)` 인자로 넘기되, 전송기가 미리 선언한 **bearer 대상** `configured(…, bearer_to={Target(...)})`(소셜: 제공자 설정의 사용자 정보 끝점 하나 — 토큰을 발급한 그 제공자)에만 실린다. 대상 밖 요청에 `bearer=`를 주면 `OutboundRefused(reason=credentials)`. 부른 쪽이 `headers=`·본문으로 `Authorization`·`Cookie`·선언된 머리·폼 칸 이름을 직접 넣으면 거부(`reason=credentials`). **교차 출처 판정을 먼저 한다**: 요청이 비밀(`credentials`나 `bearer`)을 필요로 하는데 대상 출처가 `origins` 밖이면(discovery가 다른 출처의 `userinfo_endpoint`를 알려 준 경우) 비밀 없이 보내지 않고 `OutboundRefused(reason=credentials)`. 비밀이 필요 없는 요청(JWKS·discovery 문서)만 `public` 전송기로 넘어간다 |
| 주소 정규화(홉마다, 한 번) | URL 호스트 문법: DNS 이름(IDNA, 소문자) · 표준 점 십진 IPv4(`a.b.c.d`, 각 0–255, 앞 0 없음) · 괄호 IPv6만. 비표준 리터럴(`2130706433`·`0177.0.0.1`·`0x7f.1`·`127.1`·zone id `%`)은 `reason=host`. 사용자 정보(`user@`) 거부. 이름을 해석기로 **한 번** 해석 → 주소마다 `ipaddress` 객체로 만들고 IPv4 매핑(`::ffff:0:0/96`)은 IPv4로 풀어 판정 → **모두** 허용 계열이어야 한다(혼합 DNS — 하나라도 아니면 전부 거부) |
| 허용 계열 | IPv4 `is_global`이고 멀티캐스트·예약 아님. IPv6는 `2000::/3` 안 `is_global`이고 다음 전환 대역이 아님: NAT64 `64:ff9b::/96`·`64:ff9b:1::/48`, 6to4 `2002::/16`, Teredo `2001::/32`, IPv4 호환 `::/96` — **풀어 다시 판정하지 않고 거부**한다(런타임마다 다른 풀이를 믿지 않는다). 허용 목록 출처만 예외 |
| 연결 | 검사한 IP로 연결하고 TLS SNI·`Host`·인증서 검증은 원래 이름. 연결은 요청마다 새로 연다(풀·keep-alive 없음 — 검증한 피어와 다른 연결을 재사용할 길을 없앤다). 연결 뒤 `getpeername()`이 검사한 IP와 같은지 확인 |
| 리다이렉트 | 자동 추종 안 함. `public`은 **GET·HEAD에서만** `limits.redirects`(기본 0)만큼 손으로 따라가며 홉마다 위 검사를 다시 한다(그 밖의 메서드는 3xx를 그대로 돌려준다). `configured`는 리다이렉트를 따르지 않는다(3xx를 그대로). **홉별 판단과 호출 단위 효과를 나눈다**: 홉마다의 주소 검사 결과는 그 홉의 판단이고, 호출 전체의 결과는 보수적으로 합친다 — 첫 홉에서 거부되면 `OutboundRefused`(바이트 0), 앞 홉이 요청 바이트를 이미 썼는데 뒤 홉이 거부되면 호출 결과는 `OutboundFailed(stage=redirect, effect=possible, extra.reason=<거부 사유>)`다(`OutboundRefused`는 호출 전체에서 바이트가 0일 때만). GET·HEAD만 따르므로 실제로는 읽기 효과지만 판정은 같은 규칙을 쓴다 |
| 마감·한도 `Limits` | 전체 마감은 **단조 시계**(`time.monotonic`) 하나로 DNS 해석(해석기를 **공유 스레드 풀**에서 돌려 남은 시간에 끊음 — 아래 「해석 풀」)·연결·TLS 손잡기·요청 쓰기·머리 읽기·본문 읽기를 모두 덮는다. 단계 상한: `connect`, 머리 64KB·100줄, 본문 `max_bytes`(받은 바이트 기준). 소켓 시간 한도를 남은 시간으로 계속 줄인다(1바이트씩 흘려도 넘지 않게 — 지금 CIMD `_DeadlineSocket`). 압축: `Accept-Encoding: identity`를 보내고 `Content-Encoding`이 identity가 아니면 실패(풀지 않는다). 정해 둔 값: `METADATA`(3초·5초·64KB·리다이렉트 3), `API`(3초·30초·1MB·0), `LLM`(5초·120초·8MB·0), `HEALTH`(3초·3초·64KB·0 — M0.1 health 기한) |
| 해석 풀 | DNS 해석은 프로세스 공유 스레드 풀에서 돈다 — 동시 실행 상한 `OUTBOUND.RESOLVER_THREADS`(기본 8)와 대기열 상한 `OUTBOUND.RESOLVER_QUEUE`(기본 32). 마감에 끊긴 해석 스레드는 끝날 때까지 자리를 차지하므로(파이썬 스레드는 죽일 수 없다) 상한이 곧 누수 상한이다. 대기열이 차면 기다리지 않고 곧바로 `OutboundFailed(stage=resolve, effect=none, extra.reason=saturated)` → `Transient`. 시험: 해석기가 계속 늦는 가짜로 반복 호출 → 살아 있는 해석 스레드 수가 상한을 넘지 않고, 넘친 호출은 포화 응답, 해석기가 돌아오면 다시 됨 |
| 프록시 | 환경 변수 `HTTP(S)_PROXY`·`NO_PROXY`를 따르지 않는다(지금 `urllib`은 따른다 — IP 고정을 무력화). 출구 프록시는 범위 밖 |
| 거부(효과 없음) | `OutboundRefused(Rejected)` `code=outbound_refused`, `extra.reason` ∈ scheme·host·userinfo·port·dns·private_address·origin·credentials·redirect. **요청 바이트를 하나도 쓰기 전에만** 난다. CIMD는 `invalid_client_metadata`로 감싸 지금 응답을 지킨다 |
| 실패(효과 확실성) | `OutboundFailed(Transient)`, `stage` ∈ resolve·connect·tls·send·headers·body·decode·redirect, `effect` ∈ `none`(요청 바이트를 쓰기 전 — resolve·connect·tls)·`possible`(한 바이트라도 썼다 — send 이후 전부). 응답 읽기의 시간 초과·크기 초과·형식(`content_types`·압축·JSON) 오류는 **모두 `OutboundFailed(effect=possible)`** 이다 — `Rejected`가 아니다(받는 쪽에서 효과가 났을 수 있다). `effect` 판정은 전송 단계에서만 하고 HTTP 상태와 섞지 않는다 |
| 부른 쪽 규칙 | 멱등하지 않은 요청(POST 등)이 `effect=possible`로 실패하면: 멱등 키를 보냈고 바깥이 그것을 보장하면 `Transient`(재시도), 재조회 능력(`lookup`)이 있으면 재조회부터, 둘 다 없으면 `NeedsHuman`(Outbox `unknown`). `effect=none`이면 `Transient`. 솔라피 발송은 지금처럼 재조회 없이 `unknown`(조회 능력 없음), SMTP는 아래 |

**관문의 입구** — 키트에서 바깥으로 나가는 HTTP는 모두 전송기를 거친다. 「입구마다 시험」은 「사설 주소로 해석되는 이름 → `OutboundRefused`·실연결 0」과 「응답 읽기 실패 → `effect=possible`·그 입구의 기존 결과(재조회·`unknown`)」 둘이다.

| 입구 | 지금 코드 | 전송기 · 한도 | 효과 실패 계약 |
|---|---|---|---|
| CIMD 메타데이터 문서 | `auth/cimd.py` `SafeFetcher`(관문의 원형 — 여기서 뽑아낸다) | `public` · `METADATA` | 읽기 — 실패는 `invalid_client_metadata` |
| 소셜 로그인 discovery·토큰·사용자 정보 | `auth/outbound.py` `send_json`(`auth/social.py` `_exchange`·`_fetch_profile`) | 제공자 설정 출처 `configured` — `FormField("client_secret", to=Target(<token_url 출처>, "POST", <token_url 경로>))`(토큰 요청에만), 사용자 정보는 같은 전송기의 `bearer_to={Target(<사용자 정보 끝점>, "GET", …)}`(그 제공자 설정의 끝점만 — 다른 출처·경로면 거부), discovery가 알려 준 다른 출처의 공개 문서는 `public` · `API` | 토큰 교환 실패는 `SocialLoginFailed`(지금 그대로) |
| 자원 서버 JWKS(`TRUSTED_ISSUERS`) | `auth/jwks.py` → `send_json` | issuer 출처 `configured`(자격증명 없음), `jwks_uri`가 다른 출처면 `public` · `METADATA` | 읽기 |
| AI 제공자(anthropic·openai, `BASE_URL`) | `ai/providers.py` `urllib_transport` | 계정 `configured`(`Header`) · `LLM` | `effect=none` → `Transient`(지금처럼 다음 경로로 갈 수 있다). `effect=possible`(응답을 잃음) → **미확정**: 제공자 과금 멱등을 약속하지 않는다 — 자동 재시도·대체 모델 호출을 하지 않고 `AiRun`을 `error`(`error_code=provider_uncertain`)로 정산하되 비용은 **예약액**(최대 비용)으로 확정한다(보수적 — 과금됐을 수 있다). 호출자에게는 `AiUnavailable`(503) 그대로(C10) |
| 알림 대행사(솔라피 발송·조회·웹훅 뒤 재조회) | `notify/solapi.py` `urllib_transport` | 계정 `configured`(`Signer` — 요청마다 HMAC) · `API` | 발송 `effect=possible` → 곧바로 `unknown`(지금 그대로 — `SolapiChannel.can_lookup=False`라 Outbox `lookup`은 `Seen.UNKNOWN`이고 대행사 재조회를 하지 않는다). `provider_id`가 있는 메시지의 **전달 상태 조회**(`status(provider_id)` — 웹훅 뒤 재조회)는 Outbox `lookup`과 별개 계약이다: 읽기 요청, 실패는 그 조회만 실패로 두고 메시지 상태는 바꾸지 않는다(지금 그대로) |
| health(M0.1, X02) | 새로 | 어댑터의 같은 전송기 · `HEALTH` | 읽기 — 실패는 `down` |
| 결제 PG(토스·포트원) — 새로 | M9(K26·K27) | 상점 계정 `configured` · `API` | 승인·취소 `effect=possible` → `unknown` + 재조회(M9) |
| 바깥 웹훅 발송(고객 등록 주소) — 새로 | 없음 — 생기는 티켓이 계약을 더한다 | `public` · `API` | 그 티켓 |
| PDF 렌더러의 바깥 자원 | M10 `url_fetcher`는 키트 정적 폴더만, 바깥 URL은 거부 | 관문을 부르지 않는다 | — |

**관문 밖(HTTP가 아니거나 SDK가 연결) — 따로 막는다**:

| 대상 | 방어 | 시험 |
|---|---|---|
| SMTP — 두 경계 | ① `notify` smtp 채널(Outbox 경유): 호스트는 배포 설정 `EMAIL_HOST`만, `EMAIL_TIMEOUT` 필수(시스템 점검 경고), TLS 인증서 검증, `DATA` 이후 끊김은 `effect=possible` 규칙 — 지금처럼 `UncertainError` → Outbox `unknown`. ② `auth/session.py` 비밀번호 재설정 메일: 요청 처리 중 **동기** `send_mail`이고 Outbox 행이 없다 — `unknown`·재시도 계약을 주지 않는다. 같은 호스트·시간 한도·TLS 점검만 적용하고, 실패 때 HTTP 응답은 지금 그대로(벡터) | ① 시간 초과 설정 없음 → 점검 경고, `DATA` 뒤 끊김 → `unknown` ② 연결 실패 → 지금 응답 그대로, 시간 한도 점검 |
| S3 | 지금 어댑터가 없다 — 끝점·지역은 설정만, 환경 프록시 끄기(`Config(proxies={})`), 다른 끝점 리다이렉트 거부는 S3 어댑터를 처음 만드는 K25(M11)가 계약·시험을 함께 넣는다 | K25 |
| MCP·웹훅 **받기** | 들어오는 요청 — 관문 대상 아님 | — |

**시험(실네트워크 없이)**: 이음매 둘 — `Resolver`(이름 → 주소들)와 `Connector`(검사한 IP로 연결). `core.outbound.testing.FakeNetwork`가 둘을 함께 바꾼다: 이름별 주소, (IP, 이름, 경로)별 응답 고정본(느린 흘림·크기 초과·압축·요청 뒤 끊김 포함), 호출 기록. Slot 어댑터 시험은 `transport=FakeNetwork().configured(...)`로 넣는다(M0.1 X02 health도 같은 것). 거부 벡터 `spec/vectors/core/outbound-addresses.json`: 127.0.0.1·10/8·172.16/12·192.168/16·100.64/10·169.254.169.254·0.0.0.0·255.255.255.255·::1·fe80::·fd00::·`::ffff:10.0.0.1`·`::ffff:8.8.8.8`(풀어서 허용)·`64:ff9b::808:808`·`64:ff9b:1::1`·`2002:0808:0808::`·`2001:0::1`(Teredo)·`::808:808`·비표준 리터럴 넷·혼합 DNS(공인+사설)·공인 둘. 재결속 — 해석기가 처음 공인, 두 번째 사설을 주어도 연결은 처음 IP로 한 번. 리다이렉트 — GET에서 공인 → 사설 `Location`은 둘째 홉 거부 → 호출 결과 `OutboundFailed(stage=redirect, effect=possible)`(첫 홉에서 거부면 `OutboundRefused`), POST의 3xx는 따르지 않음, 비밀이 필요한 요청이 다른 출처로 넘어가면 `OutboundRefused(credentials)`, `configured`는 3xx를 그대로. 자격증명 — 비밀마다 머리·폼 칸·서명이 그 대상 요청(출처·메서드·경로)에만 실리고(소셜 토큰 요청엔 `client_secret`만, 사용자 정보 요청엔 bearer만)(가짜 서버가 받은 바이트로 확인) 다른 출처 요청에는 0, 부른 쪽이 선언된 폼 칸 이름을 본문에 넣으면 거부, `Signer`는 요청마다 한 번 불림. 해석 풀 — 포화·반복 지연. 실소켓 시험 하나: 127.0.0.1 TLS 시험 서버(허용 목록)로 IP 고정·SNI·`getpeername`·전체 마감(1바이트씩 흘림)·느린 해석.

**정적 검사**: ruff `TID251` banned-api에 `urllib.request`·`http.client`·`httpx`·`requests`·`urllib3`·`socket.create_connection`·`socket.getaddrinfo`·`socket.socket`을 더하고 `core/outbound.py`만 줄 단위 예외(S3 어댑터 모듈은 `boto3`만 쓴다). 문자열 import(`import_module("urllib.request")`)는 `tools/check_clock.py`의 동적 import 목록에 같은 이름을 더해 막는다.

#### ④ 운영 설정 등록부 — `sandcorp_kit.core.ops`

**경계**: `SANDCORP_KIT`(settings.py)는 **배포 설정** — 환경마다 다를 수 있는 것, 비밀, 바깥 주소, 어댑터 바인딩(M0.1), 재시작이 필요한 것. 운영 설정은 **업무 정책값** — 어느 환경에서 돌든 같아야 하고 운영자가 재배포 없이 바꾸며, 누가 언제 무엇을 무엇으로 바꿨는지 남아야 하는 값(예: 예약 취소 마감 시간, 정산 수수료 bp, 광고 발송 금지 시간대). 같은 값을 두 곳에 두지 않는다 — 운영 설정으로 선언한 이름은 `SANDCORP_KIT`에서 읽지 않는다.

```python
CANCEL_HOURS = ops_setting("booking.cancel_deadline_hours", Int(0, 168), default=24,
                           scope="tenant", label="예약 취소 마감(시간 전)")
CANCEL_HOURS.get()   # 테넌트 값 → 전역 값 → 선언 기본값
```

| 규약 | 내용 |
|---|---|
| 선언 | `ops_setting(name, kind, *, default, scope, label, read_scope=None)`. 이름은 `<모듈>.<…>` 소문자, 앱의 `ops.py`에서 선언(앱 적재 때 모음, 이름 겹침은 설정 오류). 형식 `Int(min, max)`·`Decimal(min, max, places)`·`Bool()`·`Choice(values)`·`Text(max_len)`·`Duration(min, max)`. 기본값도 범위 검사. **비밀은 선언할 수 없다** |
| 키 범위 | `scope="global"` — 전역 전용(전역 행만, 테넌트 값 없음). `scope="tenant"` — 테넌트 행 → 전역 행(테넌트 기본값) → 선언 기본값. 단일 테넌트에서는 기본 테넌트 행 |
| 저장 | `OpsSettings(scope_key, tenant null\|FK, values JSON, version)` — 범위마다 **행 하나**. `scope_key`는 NOT NULL 문자열(`"*"` 전역, 아니면 테넌트 id)이고 **유일 제약** — 조건부 유일 제약이 없는 MySQL을 포함해 지원 DB 전부에서 전역 행이 둘 생기지 않는다. **전역 행은 미리 만든다** — `kit_core` 마이그레이션이 `scope_key="*"` 행을 만든다. 그래서 전역 쓰기는 늘 있는 행을 잠근다(첫 쓰기 경합 없음). **존재 검사는 마이그레이션 뒤에만 강제한다**: Django 시스템 점검(`check`·`migrate` 전 점검)에서는 DB를 보지 않는다 — 새 DB의 `migrate`·관리 명령이 막히지 않는다. 표·전역 행 검사는 준비 상태 `readyz`(행 없음·적용 안 된 `kit_core` 마이그레이션 → 503 `not_ready`)와 `kit_check`(`kit_core.E131` — 배포 뒤 점검)가 한다. 마이그레이션 전에 `get()`이 불리면 선언 기본값을 돌려주고 운영 로그 한 줄(쓰기는 `Conflict` `ops_not_migrated`) |
| 쓰기 행렬 | 아래 표. 서비스 함수 안에서 판정한다(HTTP 뷰·CLI·admin action이 따로 판정하지 않는다) |
| 읽기 스냅숏 | 아래 「스냅숏」 |
| 저장된 값 다시 검사 | 읽을 때 선언으로 다시 검사한다 — 선언이 좁아져 범위 밖이 된 값은 다음 단계로 넘어가고 운영 로그·`kit_check` 경고 |
| 바꾸기 | `update_ops_settings(principal, {name: value}, *, tenant: Tenant \| None, reason)` 하나. 등록부 밖 이름 → `Rejected`(`unknown_setting`), 범위 밖 → `Rejected`(`invalid_args`, `fields={name: ["out_of_range"]}`), 키 범위 위반 → `Rejected`(`fields={name: ["global_only"]}`) — 하나라도 틀리면 아무것도 바꾸지 않는다 |
| 원자성 | 한 `transaction.atomic()` 안에서: ① 테넌트 행이 없을 수 있으면 먼저 DB별 upsert로 행을 보장한다 — Django `bulk_create([행], update_conflicts=True, update_fields=["scope_key"], **충돌 대상**)`. 충돌 대상은 백엔드 능력으로 가른다: `connection.features.supports_update_conflicts_with_target`가 참(PostgreSQL·SQLite)이면 `unique_fields=["scope_key"]`(`INSERT … ON CONFLICT (scope_key) DO UPDATE`), 거짓(MySQL — 대상을 넘기면 `NotSupportedError`)이면 `unique_fields`를 **생략**한다(`INSERT … ON DUPLICATE KEY UPDATE` — 값은 바꾸지 않는 빈 갱신). MySQL의 `ON DUPLICATE KEY`는 표의 **모든** 유일 키에 걸리므로, `OpsSettings`의 유일 제약은 기본 키와 `scope_key` 둘뿐이어야 한다 — 마이그레이션 시험이 MySQL에서 `information_schema.STATISTICS`의 유일 색인이 정확히 둘(`PRIMARY`·`kit_core_opssettings_scope_key`)인지 확인한다(셋째가 생기면 실패 — 다른 키 충돌을 빈 갱신으로 삼키지 않게). `ignore_conflicts`는 쓰지 않는다(MySQL `INSERT IGNORE`가 다른 오류까지 경고로 삼킨다). 없는 행에 `FOR UPDATE`를 걸지 않으므로 MySQL 갭 잠금 교착이 생기지 않는다 ② 범위 행 `SELECT … FOR UPDATE`(이제 늘 있다) → `version+1` → 이력 `OpsSettingChange(scope_key, tenant, name, before, after, actor_user_id, actor_sub, via, reason, at)` → 감사(아래) ③ 커밋. **무결성 오류는 제약 이름으로 가린다** — 이 함수가 예상하는 것은 `scope_key` 유일 제약(`kit_core_opssettings_scope_key`) 하나뿐이고, 이름을 DB별로 뽑는다(PostgreSQL `diag.constraint_name`, MySQL 오류 1062의 키 이름, SQLite `UNIQUE constraint failed: <표>.<열>`). 다른 제약의 `IntegrityError`는 그대로 올린다. MySQL 교착(1213)은 `Transient`로 바꿔 올린다(같은 요청 재시도 없음). **감사 연동**: 감사 모듈(M4)이 있으면 명시적 `audit.record_change(...)`를 같은 트랜잭션에서 부른다 — `track`(모델 저장·삭제 신호용)을 쓰지 않는다. 갱신 호출 하나에 감사 행 **하나**(바꾼 이름 전부의 before·after를 한 행에). 감사 기록이 실패하면 예외가 바깥으로 나가 설정·이력까지 롤백된다(감사 없는 변경은 없다). 감사 모듈이 없으면 이력만 남는다. 부른 쪽의 바깥 `atomic`이 롤백되면 셋 모두 없다. 신호 `core.ops_setting.changed`는 지금 규약대로 낸다 |
| 보기 | `GET /kit/ops/settings`(값·출처 tenant·global·default·형식·범위), `PATCH`는 위 함수, `kit_ops list`·`kit_ops set`. `read_scope`가 있는 값은 그 스코프가 없으면 값 대신 `null`과 `"hidden": true`(이름·형식은 보인다) |
| 스냅숏(결과 행) | 돈·기한에 영향을 준 값은 그 결과 행에 그때 값을 남긴다(예: 정산 행의 `fee_bps`) |

**쓰기 행렬** — 대상 테넌트·실효 권한·키 범위를 함수 안에서 함께 본다.

| 주체 | `tenant=T`(테넌트 값) | `tenant=None`(전역 값 — 전역 전용 키, 테넌트 키의 전역 기본값) |
|---|---|---|
| 사람(세션·OAuth) | 주체의 테넌트가 T이고(`principal.tenant_id == T.id`, 다르면 `NotFound` — 존재를 드러내지 않는다) `perm.check(principal, "kit.settings.update")`, 값마다 `read_scope`가 있으면 그것도. 전역 전용 키 → `global_only` | 거부(`NotPermitted`) — 전역 값은 사람이 HTTP로 바꾸지 않는다 |
| `system`(신뢰된 쓰기 진입점 — 관리 명령 `kit_ops set --tenant <slug>`·`--global`, 데이터 마이그레이션) | 됨(이력 `via=cli`·`migration`) | 됨 |
| AI·MCP·작업 주체 | 거부(`NotPermitted`) — 운영 설정 쓰기 도구를 두지 않는다 | 거부 |
| perm 미설치 | HTTP 쓰기는 501 `feature_unavailable`(`module: perm`), 관리 명령은 됨 | 관리 명령만 |

**신뢰된 쓰기 진입점** — `system` 줄은 `principal.kind == "system"`만으로 고르지 않는다. 서비스는 주체 외에 진입점 표지 `via`를 받고, `system` 행렬은 `via ∈ {cli, migration}`이고 그 표지가 `core.ops.trusted_entry(via)`로 만들어졌을 때만 적용한다. `trusted_entry`는 `management/commands/`·`migrations/` 모듈에서만 부를 수 있다(검사기 — 다른 자리의 호출은 실패). 그래서 워커·작업이 `system` 주체로 돌아도 운영 설정을 쓰지 못한다(AI·MCP·작업 줄). 시험: `system` 주체 + `via=cli`를 HTTP 뷰에서 흉내 → 거부, 작업 본문의 `system` 주체 → 거부.

**스냅숏(요청당 한 번)** — ContextVar `ops_scope()`.

| 규약 | 내용 |
|---|---|
| 키 | 스냅숏은 `{테넌트 id 또는 None: 값}` — 한 범위 안에서 `with_tenant`로 테넌트를 바꾸면(global 작업의 테넌트 순회) 그 테넌트의 첫 `get()`이 `WHERE scope_key IN ('*', <id>)` 한 번으로 읽는다. 다른 테넌트의 값이 재사용되지 않는다 |
| 수명 | `ops_scope()`는 들어갈 때 새 스냅숏, 나올 때 이전 값을 **토큰으로 복원**한다(중첩 가능). `TenantMiddleware`가 요청마다(동기·비동기 모두), 워커가 Outbox 행·`JobRun`·구독 배달마다, `kit_jobs`의 테넌트 하위 실행마다, 관리 명령은 명령 하나마다 연다. 범위 밖은 매번 새로 읽는다 |
| 비동기 | 자식 task는 ContextVar 복사로 같은 스냅숏 객체를 본다 — 스냅숏의 테넌트별 값은 바꾸지 않고 통째로 갈아 끼운다(변경 불가 사전). 자식 task가 연 `ops_scope`는 부모에 새지 않는다 |
| 쓰기 뒤 | 같은 범위(`ops_scope`) 안에서 `update_ops_settings`가 한 번이라도 불리면 **스냅숏 전체를 버리고**(모든 테넌트·전역 값) 그 범위가 끝날 때까지 `get()`마다 DB에서 읽는다 — 전역 값 변경이 모든 테넌트의 fallback에 닿으므로 쓴 키 하나만 표시하지 않는다. 표지는 범위 객체에 두고, 바깥 범위(중첩)와 같은 범위를 공유하는 자식 task에도 전한다. 커밋 뒤에도 다시 스냅숏을 만들지 않는다(바깥 트랜잭션 롤백 뒤 옛 값이 다시 보여야 하므로). 시험: 커밋 뒤 새 값, 바깥 롤백 뒤 옛 값, 중첩 범위 안쪽 쓰기 → 바깥도 DB 읽기, 자식 task 쓰기 → 부모 범위도 DB 읽기, 다른 범위(다음 요청)는 새 스냅숏 |
| 캐시 | 프로세스 간 캐시는 두지 않는다 — 무효화할 것이 없다 |

**입구 표**

| 입구 | 하는 일 | 시험 |
|---|---|---|
| `PATCH /kit/ops/settings` | `update_ops_settings` | 행렬의 사람 줄 전부, 다른 테넌트 지정 → `NotFound` |
| `kit_ops set` | 같은 함수(`system`) | 전역·테넌트, 이력 `via=cli` |
| 관리 화면 | `OpsSettings`·`OpsSettingChange`는 읽기 전용 등록(쓰기 폼 없음, 시스템 점검) | 관리 화면 POST로 바꾸기 → 거부 |
| 데이터 마이그레이션 | `core.ops.migrate_values(apps, {name: value}, *, tenant_slug=None, reason, declared)` — 역사적 모델(`apps.get_model("kit_core", "OpsSettings")`)로 쓰고, 검증은 지금 선언이 아니라 마이그레이션 파일에 고정한 선언(`declared` — 이름·형식·범위의 그때 판)으로 한다. 이력 `via=migration`, 감사는 남기지 않는다(마이그레이션 시점에 감사 표가 없을 수 있다 — 이력이 기록) | 마이그레이션 뒤 이력 1행, 선언이 뒤에 좁아져도 옛 마이그레이션이 그대로 돎 |
| 읽기 `get()`·`GET`·`kit_ops list` | 스냅숏·`read_scope` | 열 번 `get()` → SELECT 1, 테넌트 순회 시 테넌트마다 1, `read_scope` 없는 주체에 값 숨김 |
| 직접 ORM 쓰기 | ② 상태 쓰기 정적 검사가 `OpsSettings`·`OpsSettingChange`도 막는다 | 검사기 부정 사례 |

#### ⑤ 이벤트 구독 멱등 — `sandcorp_kit.core.events`

```python
@subscriber("sheets.import.committed", group="demo.welcome_students")
def welcome(event: EventEnvelope) -> None: ...

emit("sheets.import.committed", aggregate=job, payload={"job": job.pk}, signal_kwargs={...})
```

| 규약 | 내용 |
|---|---|
| 관계 | Outbox **위에 얹는다**. Outbox topic 처리기는 「바깥 효과 하나 보내기」(`send`·`lookup`·`failed`), 구독자는 「도메인 사건에 대한 안쪽 반응」. 동기 신호(같은 트랜잭션, 모델 인스턴스를 넘김)는 그대로 두고 `emit`이 함께 보낸다 |
| `EventEnvelope` | `event_id`, `source`(`kit` 또는 `<어댑터>:<계정 ID>` — 바깥 사건), `name`, `tenant_id`(global이면 null), `aggregate`(`"<앱 라벨>.<모델>:<id>"`), `occurred_at`(키트 시계, 바깥 사건은 바깥 시각), `received_at`(이 `emit` 호출이 사건을 받은 시각 — 키트 사건은 `occurred_at`과 같다. 봉투와 함께 Outbox 행에 저장되고 재시도·재큐에도 바뀌지 않는다), `deadline_basis`(`occurred_at`·`received_at` — 아래 기한), `schema_version`(기본 1), `payload`(JSON — id만, 개인정보 원문 없음), `actor`(`sub`·`kind`·`via`) |
| 이벤트 id | 키트 사건은 `emit`이 `new_ulid()`. 바깥 사건(PG·대행사 웹훅)은 `emit(…, source=…, event_id=<바깥 id>)` |
| 멱등 키 | **`(tenant_id, source, name, group, event_id)`** — 테넌트·출처·이벤트가 다르면 같은 바깥 id라도 다른 사건이다. **NULL을 키에 두지 않는다**: 저장 키 `event_key`는 정규 직렬화 `"v1" \| tenant \| source \| name \| group \| event_id`(구분자 `\|`, 각 칸은 `%`·`\|`를 퍼센트 인코딩, 전역 사건의 tenant는 `-`)의 SHA-256 16진 64자, `CharField(64)` NOT NULL + 유일 제약(`kit_core_processedevent_key`). 다섯 칸은 조회·운영용으로 따로 저장한다. Outbox 행 `idempotency_key`도 같은 `event_key` |
| 펼치기 | `emit`은 업무 트랜잭션 안에서 구독 그룹마다 Outbox 행 하나(topic `core.event`). 구독자가 없으면 행 0. 나중에 생긴 그룹은 지난 사건을 받지 않는다. 업무 트랜잭션이 롤백되면 행도 없다 |
| 배달 | 워커의 `core.event` 처리기가 `with_tenant`·`ops_scope` 안에서 `transaction.atomic()`을 열고 ① savepoint 안에서 `ProcessedEvent` INSERT — `IntegrityError`는 **제약 이름**(④와 같은 DB별 추출)이 `kit_core_processedevent_key`일 때만 「이미 처리됨」(savepoint만 되돌리고 구독자를 부르지 않고 `done`), 다른 제약이면 다시 올린다 ② 구독자를 부른다 ③ 커밋. 구독자 예외는 처리 표 행까지 되돌리고 ① 워커 결과 표대로. **Outbox 완료와의 결속**: 처리 표 커밋 뒤 Outbox `finish`를 잃으면(임대 만료) 다시 집힌 행의 `lookup`이 같은 `event_key`의 처리 표 행을 보고 `DONE` — 구독자를 두 번 부르지 않는다 |
| 구독자 효과 | DB 쓰기와 Outbox `enqueue`뿐(같은 트랜잭션이라 DB 효과는 정확히 한 번). 구독자가 낸 Outbox 행의 `idempotency_key`는 `<group>:<event_key>:<구독자가 준 이름>`으로 고정. **직접 효과는 효과 입구 자체가 막는다**: 배달 중에는 문맥 표지가 서고, 효과 입구가 표지를 보면 설정 오류 `SubscriberSideEffect`(→ `dead` + 알림). **Y17 시점의 효과 경계**(Slot 이전 전 — 지금 코드에 있는 것만): ① ③ 전송기 `fetch`(Y12–Y14 뒤 키트의 바깥 HTTP 전부 — 솔라피·AI·소셜·JWKS·CIMD), ② 지금의 효과 해석 함수 `notify.channels.channel_for()`·`ai.providers.provider()` — 채널·제공자 객체를 얻는 자리에서 막는다(해석 결과를 미리 쥔 코드가 없게 `send`·`complete`도 같은 표지를 본다), ③ 메일: 키트는 `EMAIL_BACKEND`를 감싸는 `sandcorp_kit.core.mail.GuardedBackend`(원래 백엔드는 `SANDCORP_KIT["EMAIL_BACKEND"]`)를 쓰고 시스템 점검(`kit_core.E141`)이 감쌌는지 본다 — Django `send_mail`·`EmailMessage.send`(notify smtp 채널·재설정 메일)가 모두 `send_messages`에서 막힌다. **허용 메일 연결은 이 기본 연결 하나**다: `get_connection(backend=…)`의 백엔드 지정과 `smtplib.SMTP`·`SMTP_SSL` 직접 사용은 banned-api(예외 없음 — `notify/channels.py`는 `smtplib`의 예외 클래스만 쓴다). X01·X02가 채널·제공자를 Slot으로 옮길 때 ②의 표지 검사를 Slot 해석(효과 자리)으로 옮긴다(X 티켓 몫 — Y17은 Slot에 기대지 않는다). 파일 import 검사(`subscribers.py`의 `core.outbound`·어댑터 import 금지)는 보조다. 시험: 구독자 → 다른 모듈의 헬퍼 → `send_mail`·전송기·`channel_for`·`provider` → 막힘(헬퍼 경유), 감싸지 않은 `EMAIL_BACKEND` → 점검 오류, 배달 밖 같은 호출 → 통과 |
| 보관·수신 기한 | `ProcessedEvent`는 **영속 tombstone**이다 — 지우지도 정리하지도 않는다(작은 행 — 해시 키 + 다섯 칸 + 시각). `EVENTS.REPLAY_DAYS`(기본 400일)는 **수신 기한**으로만 쓴다: 기준 시각이 `now − REPLAY_DAYS`보다 오래된 사건은 받지 않는다 — `emit`·배달·`requeue`가 거부(`Rejected` `event_too_old` — 배달이면 `dead` + 운영 로그). 기준 시각은 키트 사건이면 `occurred_at`, 바깥 사건은 출처 어댑터가 「`occurred_at`이 안정적(같은 사건의 재전송에 같은 값)」이라고 선언(능력 `stable_occurred_at`)했을 때만 `occurred_at`, 아니면 그 봉투의 `received_at`이다(재전송마다 바뀌는 바깥 시각으로 기한을 판정하지 않는다). **최초 수신 시각은 저장하지 않는다** — 보장 범위: ⓐ 중복 처리 방지는 기한과 무관하게 영속 `ProcessedEvent`가 보장한다(기한은 정확성 장치가 아니다). ⓑ 「사건이 오래됐는지」는 키트 사건과 `stable_occurred_at` 출처에서만 보장한다. ⓒ 그 밖의 바깥 출처는 「이 수신(봉투)이 기한 안에 배달·재큐되는가」만 보장한다 — 같은 사건의 재전송은 새 봉투·새 `received_at`이므로 기한으로 막히지 않는다(옛 사건 재전송 거부는 약속하지 않는다). 최초 수신 시각 표(키 `(tenant, source, name, event_id)`·동시 최초 수신·보관)는 범위 밖 「후속」 |
| dead | 운영 알림, `manage.py kit_events dead`(목록)·`requeue <outbox id>`. 재큐는 두 명령 모두 Y07의 `outbox.requeue()` 한 길이고, `core.event` topic의 재큐 적격 훅(Y17이 등록)이 수신 기한 밖 사건을 거부한다 — `kit_outbox requeue`로 `core.event` 행을 재큐해도 같은 검사를 거친다. 재큐 뒤 배달은 `ProcessedEvent` 검사를 그대로 거친다 |
| 선언 검사 | `spec/events.md`에 없는 이름을 `emit`·`subscriber`하면 설정 오류. `(event, group)` 겹침도 |

**입구 표**

| 입구 | 시험 |
|---|---|
| 첫 배달 | 구독자 효과 1번, 처리 표 1행 |
| 임대 만료 재배달 | 같은 Outbox 행 재집기 → 구독자 0번 |
| 같은 바깥 사건 다시(웹훅 재전송) | 새 Outbox 행이어도 멱등 키 같음 → 0번. 다른 테넌트·출처의 같은 바깥 id → 각자 1번 |
| 키 직렬화·NULL | 전역 사건(tenant 없음) 같은 키 두 번 → 처리 표 1행, 테넌트·이름·그룹 중 하나만 다른 키 → 각자 1행, 칸 안의 `\|`·`%` → 충돌 없음, 두 연결 동시 INSERT → 1행 + 다른 하나는 「이미 처리됨」 — PostgreSQL·MySQL 각각(SQLite는 한 연결 순차 시험만 — ② 「SQLite 지원 범위」) |
| 수신 기한 기준 | `stable_occurred_at` 없는 출처의 재전송(바깥 시각이 바뀜) → 그 봉투의 `received_at` 기준(재전송은 막히지 않음 — 보장 범위 ⓒ), 재시도·재큐가 `received_at`을 바꾸지 않음, 키트 사건 → `occurred_at` 기준, 기한 400일 경계 |
| `kit_events requeue`·`kit_outbox requeue` | 처리된 사건 → 0번, 수신 기한 밖 → 거부 |
| 구독자 예외·롤백 | 처리 표 행 없음, 재시도에서 1번 |
| 직접 효과 | 구독자에서 전송기·`channel_for`·`provider`·`send_mail` → `SubscriberSideEffect`(Slot 해석은 X01·X02가 더함), `subscribers.py`의 어댑터 import → 검사기 |
| 다른 무결성 오류 | 구독자 안의 다른 유일 위반 → 중복으로 삼키지 않고 오류 |

**옮길 것 — 이벤트 11개**: `spec/events.md`에 이벤트마다 호환 칸을 더한다 — **emit 자리**(파일·함수), 동기 신호의 sender·kwargs(그대로), 봉투 `payload`가 뽑는 id 필드(모델 인자에서 어떤 속성인지), 발행 조건, 같은 트랜잭션 안 순서(예: 규칙 auto 제안의 `ai.proposal.created` → `ai.proposal.decided` 연속 둘), 롤백 동작, global/tenant(`tenant_id` null 여부), AI 정산과의 순서(**지금 계약 보존** — `ai.run.completed` 동기 신호는 `budget.reserve`·`settle`의 트랜잭션 **안**(커밋 전)에서 나간다. 구독 Outbox 행은 같은 트랜잭션에 쓰이므로 구독자는 커밋 뒤에만 배달받는다 — 두 길(동기 신호 커밋 전·구독 커밋 뒤)을 벡터 둘로, 정산 롤백 → 신호 수신자 쓰기도 롤백·구독 행 0). 이벤트마다 `spec/vectors/core/events/<이름>.json`(신호 인자·봉투·행 수)으로 호환 벡터를 두고 옮기기 전에 찍는다.

#### ⑥ `PhoneNumber` 값 객체 — `sandcorp_kit.core.phone`

| 규약 | 내용 |
|---|---|
| 문법(정규화 **전** — 바깥 입력) | 허용 문자: ASCII 숫자, 맨 앞 `+` 하나, 구분자 ASCII 공백·`-`·`.`, 괄호 `(`·`)`. **괄호는 한 쌍만, 첫 숫자 덩이만 감싼다**(`(02) 123-4567`, `(010)1234-5678`, `+82 (10) 1234-5678`) — 그 밖의 자리·짝 안 맞음·빈 괄호는 `chars`. **구분자 없는 국내 번호**(`01012345678`, `0212345678`)는 허용 — 덩이 구조 판정 없이 번호 계획으로만 본다. 구분자 연속은 하나로 보지 않는다(`--`·두 칸 공백은 `chars`). Unicode 구분자(NBSP·전각 숫자·`‐`·`–`·`~`·`〜`)는 바꾸지 않고 `chars`로 거부(몰래 NFKC 하지 않는다). 숫자 덩이 수가 한 번호 꼴(국내 2–3덩이, 국제 `+` 뒤 1–5덩이)을 넘으면 `multiple`. `tel:` 꼴은 바깥 입력 문법이 아니다(`chars`) — 저장 역직렬화만 받는다(「저장 표현」) |
| 여러 번호 | `,`·`;`·`/`·`|`·줄바꿈이 있거나, 덩이 구조가 두 번호로 읽히면(`010-1111-2222 010-3333-4444`) `InvalidPhone(reason=multiple)` |
| 국가 앞머리 | `+82`·`0082`·`82`(뒤 국내 번호가 맞을 때만)를 국내로 모으고 그 뒤 `0`은 있든 없든 하나로. `+`가 다른 나라면 E.164 길이(총 8–15자리)만 검사, `kind=international` |
| 국내 번호 계획 | 휴대 `010` **11자리만**(010-XXXX-XXXX), 옛 휴대 `011·016·017·018·019` 10–11자리(`kind=mobile`, `legacy=True`), 서울 `02` 9–10자리, 지역 `0[3-6][1-5]` 10–11자리, 인터넷 `070` 11자리, 대표 `15xx`·`16xx`·`18xx` 8자리(`17xx` 등 그 밖의 1로 시작하는 8자리는 `prefix`), 안심·평생 `050x`(`0502`–`0508`) **11–12자리**(`0505-123-4567` 11자리, `0502-1234-5678` 12자리). 대표·`050x`는 **거부하지 않고 보존**한다 — 받을 수 있는지는 채널 정책(아래)이 판정 |
| 저장 표현 | `canonical`: 국제 전화가 되는 번호는 E.164(`+821012345678`), 국내 전용(대표 `15xx`·`16xx`·`18xx`)은 RFC 3966 지역 번호 `tel:15881234;phone-context=+82`. 저장·비교·수신 거부 대조는 `canonical` 하나. 역직렬화 `PhoneNumber.from_canonical(s)`는 `+`로 시작하는 E.164와 `tel:<숫자>;phone-context=+82`만 받는다(바깥 문법과 따로). 왕복 시험: 모든 벡터에서 `from_canonical(parse(x).canonical) == parse(x)`, `parse(parse(x).formatted()).canonical == parse(x).canonical` |
| 값 | `canonical`, `kind`(mobile·landline·voip·representative·safe·international), `legacy`(옛 휴대 011·016·017·018·019), `accept_kind`(채널 정책의 이름 — `mobile`, 옛 휴대는 `mobile_legacy`, 그 밖은 `kind` 그대로), `national()`(`01012345678` — 대행사로), `formatted()`(`010-1234-5678`, `02-123-4567`, `1588-1234`, `0505-123-4567`·`0502-1234-5678`, 나라 밖 `+1 2025550123`), `masked()`(`010-****-5678` — M13 벡터와 같은 규칙) |
| 엑셀 숫자 보정 | 시트 읽기가 숫자 칸(정수형)을 받은 경우만: 9–10자리이고 앞이 `1`(휴대 `10…`) 또는 `2`–`6`·`70`이면 앞에 `0`을 붙여 넘긴다(지금 `reader._phone` 동작). 소수·지수 표기·문자 칸은 보정하지 않는다 — `parse`가 판정 |
| `PhoneNumberField` | `CharField(max_length=40)`에 `canonical` 저장, 읽으면 `PhoneNumber`, `to_python`·폼·모델 검증은 `parse`(→ `ValidationError(code="invalid_phone")`). `pii="phone"`(M13) 기본 |
| 오류 | `InvalidPhone(Rejected)` `code=invalid_phone`, `reason` ∈ empty·chars·length·prefix·multiple·not_mobile |
| 채널 정책 | 받을 수 있는 종류는 파서가 아니라 설정 `NOTIFY.ACCEPT_KINDS`가 정한다 — 우선순위: 채널별 값(`{"sms": [...], "lms": [...], "alimtalk": [...]}`) → `"*"` 값 → 기본 `["mobile"]`. 이름은 `accept_kind`. 대표·`050x`·옛 휴대(`mobile_legacy`)는 대행사 지원이 확인된 채널에만 **명시**해서 연다. 대체 발송(알림톡 → sms/lms)은 새 채널의 정책으로 **다시 검사**한다 — 거부면 대체 메시지를 만들지 않고 원 메시지 `failed` 그대로(운영 로그). 옛 휴대 번호: 이미 저장된 값과 수신 거부 대조는 보존하고, 새 발송은 기본 거부(`not_mobile`, `extra.kind=mobile_legacy`). email 채널은 이 정책 밖 |
| 데모 값 | 데모·fake 데이터는 `010-0000-0000`–`010-0000-9999`만 쓴다(데모 범위). `DEMO_MODE`의 `kit_check --demo`(K33)는 저장된 번호 중 데모 범위 밖·`050x`·대표 번호를 실번호로 보고 실패한다 |

**옮기기** — Y11 마이그레이션.

| 대상 | 규칙 |
|---|---|
| `OptOut` | **의미는 지금 그대로** — (tenant, recipient) 하나가 그 테넌트의 **모든 광고 채널** 수신 거부다(채널별 제약으로 바꾸지 않는다). 바뀌는 것은 `recipient` 정규화뿐: 테넌트마다 `parse` → `canonical`(E.164, 국내 전용 번호는 `tel:` 꼴)로 바꾸고, 같은 번호의 여러 표기가 한 `canonical`로 모이면 **한 행으로 병합**한다(가장 이른 `created_at`을 남김). 병합한 행마다 기록 표 `OptOutMerge(tenant, kept_id, kept_recipient, merged_recipient, merged_created_at, migration, at)`에 한 줄. 파싱 안 되는 행·이메일 행은 원문 그대로 둔다(대조는 `canonical` 비교 + 원문 비교 — 옛 거부가 빠지지 않는다). 기존 유일 제약 `(tenant, recipient)`는 그대로(병합 뒤라 위반 없음). **비가역 이전**이다 — 병합은 되돌리지 않고(`RunPython`의 역방향 없음 — `migrate` 되돌림은 `IrreversibleError`), 원래 표기는 `OptOutMerge`에만 남는다. 출시 전이라 실고객 데이터는 없다 |
| 대기 `Message`(queued·sending·accepted·unknown) | `recipient`를 `canonical`로 바꾼다. 파싱 안 되는 대기 행은 그대로 두고 발송 때 `failed`(`invalid_phone`, 대체 발송 없음 — 같은 번호로 대체할 수 없다) |
| 대체 발송 | 새 `Message`는 원 메시지의 `canonical`을 그대로 쓰고, 새 채널의 `ACCEPT_KINDS`와 수신 거부를 다시 대조. 원 메시지가 `invalid_phone`으로 최종 실패했으면 대체 발송을 부르지 않는다(같은 번호로 대체할 수 없다) |
| 끝난 `Message` | 바꾸지 않는다(기록) |
| 대조 시험 | 하이픈 모양으로 걸린 옛 거부 + 숫자만·`+82` 모양 발송 → 0(sms·lms·alimtalk 모두 — 채널 무관), 이메일 거부 유지, 같은 번호 세 표기 → 1행 + `OptOutMerge` 2줄, 파싱 안 되는 옛 거부의 원문 발송 → 0, 되돌림 → `IrreversibleError` |

**입구 표** — 번호 문자열이 들어오고 나가는 길마다.

| 입구 | 지금 | 성공 | 거부 | 옛 값(파싱 안 됨) |
|---|---|---|---|---|
| 엑셀 가져오기 `phone` 칸 | `sheets/reader.py` `_phone` + `cells.py` `format_phone` | 대상이 `PhoneNumberField`면 `canonical`, 일반 `CharField`면 `formatted()`(지금 저장 모양) | 줄 오류 `invalid_phone`(`CellError` — `Rejected` 하위) | — |
| 엑셀 내보내기 `phone` 칸 | `cells.py` `format_phone` | `formatted()` | 거부하지 않는다 | 원문 그대로 |
| 알림 `notify.send(to=…)`·`queue_message`·대체 발송 입구 sms·lms·alimtalk | 검사 없이 `str`, 기본 멱등 키 `default_key(template, to, related)`가 **원문** `to`로 계산 | `recipient=canonical`, 대행사에 `national()`, 기본 멱등 키는 `canonical`로 계산. **키 호환(정규 별칭)**: `Message`에 칸 `default_alias`(`CharField(200)`, NULL 허용)와 유일 제약 `(tenant, default_alias)`(`kit_notify_message_alias` — NULL은 PostgreSQL·MySQL·SQLite 모두 서로 다르게 본다)를 더한다. ① 기존 행의 `idempotency_key`는 **바꾸지 않는다**. ② Y10 마이그레이션이 기본 키로 만든 행(저장 키 = 그 행의 템플릿·원문 `recipient`·관련 대상으로 다시 계산한 `default_key`)마다 `default_alias = default_key(템플릿, canonical, 관련 대상)`을 채운다 — 원문 모양이 무엇이었든 별칭은 하나다. 같은 별칭으로 모이는 옛 행이 둘 이상이면 가장 이른 행에만 채우고 나머지는 NULL + 이전 로그(이미 중복 발송된 기록). ③ 새 요청(멱등 키 인자 없음)은 `key = default_key(템플릿, canonical, 관련 대상)`으로 `idempotency_key=key`·`default_alias=key`를 함께 쓰고, 중복 찾기는 `idempotency_key=key OR default_alias=key` — 하이픈 모양으로 예약한 뒤 E.164로 다시 요청해도 같은 별칭이라 새 행 0. ④ 동시 요청은 두 유일 제약 중 하나에 걸리고, 지금처럼 `IntegrityError` 뒤 다시 읽어 그 행을 돌려준다. 멱등 키를 직접 준 요청은 별칭을 쓰지 않는다(지금 그대로) | `invalid_phone`(`not_mobile` 포함 — 채널 정책), 쓰기 전 | 대기 행은 발송 때 `failed`(`invalid_phone`, 대체 발송 없음) |
| 알림 email 채널 | 이메일 검사 | 전화 규칙을 쓰지 않는다 | — | — |
| `recipient_for(user)` | 고객 함수의 문자열 | 채널대로 `parse` | 그 메시지 `failed`(`invalid_phone`) | — |
| `OptOut` 쓰기(`opt_out` 서비스·관리 화면·수신 거부 처리) | 원문 | `canonical`(이미 같은 `canonical`이 있으면 그 행) | `invalid_phone` | 이메일은 그대로 |
| `OptOut` 대조 | 원문 비교 | `canonical` + 원문 | — | 원문 비교 |
| 모델·관리 입력(`PhoneNumberField`) | `CharField` | `canonical` | 폼 오류 `invalid_phone` | 읽으면 `PhoneNumber` 대신 `RawPhone`(원문, `masked()`만 — 마이그레이션이 남긴 값) |
| 목록 필터 `filter[<전화>]`·`__in` | 문자열 비교 | 값마다 `parse` → `canonical` 비교 | 하나라도 틀리면 400 `invalid_filter` | — |
| 마스킹 `pii="phone"`(K30) | (새로) | `masked()` | — | 뒤 4자리만 남기고 모두 `*` |
| 전자서명 연락처(M10)·데모 실번호 검사(K33) | (새로) | `parse`·`kind`·데모 범위 | 그 티켓 | — |

정적 검사 대신 입구 시험으로 막는다 — 번호는 `str`로 오가므로 이름만으로 가를 정적 규칙이 없다. `format_phone`을 지우고(번호를 다루는 함수는 `core/phone.py` 하나), 시스템 점검이 `pii="phone"`인데 `PhoneNumberField`가 아닌 필드를 경고(`kit_core.W201`)한다. 벡터 `spec/vectors/core/phone.json`: 종류별 국내(010 10자리 거부·옛 휴대·02·지역·070·대표·`17xx` 거부·`050x`), `+82`·`0082`·`82` 모양, 국제, 문법(Unicode 구분자·물결표·연속 구분자·전각), 여러 번호(공백·콤마), 엑셀 숫자 보정, 마스킹.

#### ⑦ 상태 백엔드 — 포트 셋

키트가 프로세스 메모리나 DB 에 두던 상태를 포트 셋으로 나누고 설정 하나(`KIT_STATE_BACKEND` — db·redis·memory, 포트별 덮어쓰기 `KIT_STATE_BACKENDS`)로 백엔드를 고른다. 키트 코드는 포트만 거친다 — HTTP·관리 명령·워커가 같은 포트를 지난다. 계약의 정본은 `spec/modules/core.md` 「상태 백엔드」와 세 백엔드가 같은 묶음으로 통과하는 계약 시험이다. 토큰 원문은 어느 백엔드에도 저장하지 않는다(해시).

| 포트 | 계약(언어 중립) |
|---|---|
| `RefreshTokenStore` | `startFamily(spec, tokenHash, expiresAt)`·`lookup(tokenHash)`·`find(tokenHash, client, at, replayHash?, graceSeconds)`·`rotate(tokenHash, client, at, successorHash, successorExpiresAt, graceSeconds)`·`undoRotation(tokenHash, successorHash, rotationId)`(`rotate` 가 OK 일 때 주는 표식이 맞고 후속을 아무도 받아 가지 않았을 때만 되돌린다 — 회전이 DB 트랜잭션 안인 db 는 항상 하지 않음)·`revokeFamily(id, reason, at)`·`revokeMatching(reason, at, user?, client?, tenant?)`·`clientPksWithFamilies()`·`purgeExpired(at)`. 결과 `Outcome` ∈ OK·REPLAY·REUSED·INVALID. 회전은 조회·사용 표시·후속 발급이 **원자적**이고 같은 토큰으로 동시에 오면 하나만 OK. 쓴 토큰의 재전송은 유예 안·같은 클라이언트·후속 토큰이 아직 안 쓰였을 때만 REPLAY(같은 후속 토큰), 그 밖은 REUSED — 패밀리 폐기 |
| `DistributedLock` | `acquire(name, ttl)`(기다리지 않는다, 못 잡으면 없음)·`release(handle)`·`held(name, ttl, wait)`. 소유자 표지(`token`)가 맞을 때만 해제, 만료되면 저절로 풀리고 옛 핸들은 새 주인의 잠금을 못 푼다 |
| `KitCache` | `get`·`set(key, value, ttl)`·`add`(없을 때만)·`delete`·`incr(key, ttl)`(원자 증가, 키가 새로 생길 때만 TTL — 고정 창 카운터). 값은 문자열 |

백엔드별: **db**(기본)는 지금 동작 그대로 — 회전은 토큰 행 `SELECT … FOR UPDATE`, 행 없는 잠금은 PostgreSQL `pg_try_advisory_lock`·MySQL `GET_LOCK`, 새 표·마이그레이션 없음(캐시는 프로세스 안). **redis**는 회전을 Lua 스크립트 하나로, 잠금을 `SET NX PX` + 소유자 토큰을 대조하는 Lua 해제로(Redlock 아님, 서버 하나 가정). **memory**는 시험·단일 프로세스용이고 `DEBUG` 가 아니거나 프로세스가 둘 이상으로 감지되면 시작 때 시스템 점검 Error 로 거절한다.

**Spring**(구현은 하지 않는다 — Spring 판 보류, #167): 같은 이름의 인터페이스 셋(`RefreshTokenStore`·`DistributedLock`·`KitCache`)을 두고, `@ConditionalOnProperty` 로 백엔드 구현을 고르는 자리를 비워 둔다(설정 키는 `kit.state.backend`·`kit.state.backends.<port>`·`kit.state.redis.url`). Spring 판이 만족해야 할 것은 위 계약 시험 묶음(백엔드 매개변수, 동시성 셋 — 같은 토큰의 동시 회전은 하나만 성공·유예 재생은 같은 후속 토큰·유예 밖 재사용은 패밀리 폐기)과 `spec/vectors/auth/` 의 인가 벡터다.

**범위 밖**: 기존 DB 데이터를 redis 로 옮기는 도구, Redis Cluster·Sentinel 전용 처리. 재발송 한도·로그인 잠금은 행 갱신과 한 트랜잭션이라 DB 열에 둔다.

#### 공통

**등록 표** — 이 절의 선언 셋은 처음에 모듈 수준 사전(`MACHINES`·`OPS`·`SUBSCRIBERS`)으로 두고, 앱 적재 때 모아 겹침을 설정 오류로 본다. X03(M0.1)이 셋을 `Registry`로 옮긴다: `MACHINES`(identity = (모델 라벨, 필드), validate = 열거형 대조·끝 상태 간선), `OPS`(identity = 이름 + 선언 위치, validate = 형식·기본값 범위·비밀 금지), `SUBSCRIBERS`(identity = (이벤트, 그룹) + 함수 `(__module__, __qualname__)`, validate = events.md 이름·`subscribers.py` 위치).

**extras 경계**: 여섯 모두 `kit_core` 안, 표준 라이브러리(`http.client`·`ssl`·`socket`·`ipaddress`·`contextvars`)와 Django만. 국제 번호 자료(`phonenumbers`)·HTTP 클라이언트(`httpx`)·암호화(`cryptography`)를 쓰지 않는다. 새 표 넷 — `OpsSettings`·`OpsSettingChange`·`ProcessedEvent`·`OptOutMerge` — 과 칸 마이그레이션(`Outbox.max_attempts`는 이미 있음 — 재큐가 늘린다, `PhoneNumberField` 칸 바꾸기, `Message.default_alias`와 그 유일 제약, `OptOut` 병합). 임대 열은 바꾸지 않는다.

**옮길 때 동작 보존**: 기존 시험은 그대로 통과한다(오류 `code`·HTTP 상태·응답 본문·머리·보안 기록·감사·이벤트 신호 인자·전이 결과 불변 — 호환 벡터). 의도한 동작 변경은 이것뿐이다.

| # | 바뀌는 것 | 이유 |
|---|---|---|
| C1 | Outbox·`JobRun`에서 `send`·본문이 `Rejected`·`NotFound`·`Conflict`·`NotPermitted`를 올리면 곧바로 `dead`/`failed`(지금은 「그 밖의 예외」로 재시도) | 다시 해도 같은 결과를 8번 재시도하지 않는다 |
| C2 | 워커에서 설정 오류는 곧바로 `dead`/`failed` + 운영 알림(지금은 재시도) | 설정은 재시도로 고쳐지지 않는다 |
| C3 | MCP `ToolError` 없앰 → `Rejected(code=…)`. 도구 오류 결과에 `fields` 칸이 더해진다 | 오류 형식 하나 |
| C4 | `Transient` HTTP 응답에 `Retry-After`(값이 있을 때) | |
| C5 | AI·솔라피·소셜·JWKS 호출이 사설 주소·http·설정 밖 출처를 거부(허용 목록에 넣으면 됨), 환경 변수 프록시를 따르지 않음, 응답 압축을 받지 않음 | SSRF 관문 하나 |
| C6 | `notify.send`·`queue_message`·대체 발송이 틀린·여러·정책 밖(기본: 휴대 아님·옛 휴대) 번호를 쓰기 전에 거부(지금은 대행사에서 실패), `Message.recipient`·`OptOut.recipient`가 `canonical`, 같은 번호 여러 표기의 `OptOut` 병합(비가역, `OptOutMerge`), 기본 멱등 키가 `canonical` 기준(기존 키 유지 + 정규 별칭 `default_alias` 유일 제약으로 옛 행도 중복으로 인정) | 수신 거부 우회 막기 |
| C7 | 엑셀 `phone` 칸이 여러 번호·010 10자리·Unicode 구분자를 거부하고 `+` 국제 번호를 받음 | 다중 수신 주입 막기 |
| C8 | 전이표 넷(`ImportJob`·`JobRun`·`AiRun`·`Outbox`)의 상태 쓰기가 조건부 UPDATE로(결과 같음 — 지금 PK 저장 자리는 `ANY` 간선으로 PK 조건만, 지금보다 엄격한 조건 없음. SQLite는 개발·단위 시험 전용이라 경합 결과를 약속하지 않는다), Outbox 수동 간선 `requeue`(새로 — `attempts` 유지, `max_attempts` 늘림) | 상태 쓰기 한 자리 |
| C9 | auth `TenantRequired`가 `NoTenantContext` 하위(응답 같음), `TenantMismatch`가 `NotPermitted` 갈래(400·security 같음), M0.1 `DemoModeViolation`·`FakeNotAllowed`가 설정 오류(500/dead — 403 아님) | 갈래·code 하나 |
| C10 | AI 제공자 호출이 응답을 잃으면(`effect=possible`) 다음 경로·대체 모델로 넘어가지 않고 `AiRun` `error`(`provider_uncertain`)·비용은 예약액으로 확정 | 과금 중복 위험을 자동 재시도로 키우지 않는다 |

**Spring**: 이름과 뜻이 같다 — `KitException` 갈래 여섯 + `KitConfigException`(`@RestControllerAdvice` 하나가 HTTP로, MCP·워커도 같은 매퍼, 같은 오류 계약표 벡터), `StateMachine<S : Enum<S>>`(+ 같은 `transitions.json` 벡터, 조건부 갱신은 JPQL `UPDATE … WHERE status IN … AND attempts = ?` — 임대는 모델마다 지금 의미 그대로), `OutboundTransport`(JDK `HttpClient` + 직접 해석·IP 고정·풀 끔 — 같은 주소 벡터), `OpsSettings`(요청 범위 빈이 테넌트별로 한 번 읽음), `@KitSubscriber(event, group)` + 같은 `ProcessedEvent` 표, `PhoneNumber`(같은 파싱 벡터). ArchUnit이 정적 검사(바깥 HTTP 직접 사용·상태 필드 직접 쓰기)를 맡는다.

**시험 기준**: 도구마다 위 입구 표의 입구 하나하나 + 호환 벡터. 더해: 오류 — 계약 대조 시험(클래스·직접 응답·래퍼·동적 code·비표준 경계 넷), `invalid_token` 세 튜플 벡터(`http` 400 본문만 / `http` 401 / `mcp-transport` 401 — `WWW-Authenticate`·보안 기록), 같은 `Conflict`를 HTTP·MCP·Outbox·`JobRun`에서 409·`isError`·`dead`·`failed`(재시도 0), 설정 오류를 경계 넷에서 정제·알림(MCP는 `isError` `internal_error` 유지), `NeedsHuman` `send` → `unknown`·대체 발송 0, `lookup` 지금 동작 벡터(만료 회수 → `lookup`부터, 재시도 대기 행 → `lookup` 0회) / 전이표 — 열거형과 `kinds` 어긋남 → 설정 오류, `as_table()` = 벡터, 두 연결 같은 행 → 하나만(PostgreSQL·MySQL — SQLite는 경합 시험 없음), 넷의 실제 간선 전부(표에 없는 전이 거부), `purge_expired`가 끝 상태 행의 상태를 바꾸지 않음, 임대 만료 경계(정각·1ms 뒤) 지금 결과 벡터, `requeue` 뒤 옛 `attempts` 쓰기 0행, Message 보존 벡터, 검사기 부정 사례(별칭·인자 receiver 포함) / 관문 — 거부 벡터, 입구마다 사설 해석 → 연결 0, 응답 읽기 실패 → `effect=possible`(솔라피 재조회 없이 `unknown`, AI 미확정 → 대체 0·예약액 정산), 출처별 비밀 주입(머리·폼·서명·bearer)과 교차 출처 거부, 리다이렉트 GET·HEAD만·둘째 홉 거부의 호출 단위 결과, 해석 풀 포화, 압축·흘림·느린 해석 마감 / 운영 설정 — 행렬·신뢰된 진입점, 전역 행 미리 있음(새 DB `migrate` 통과·마이그레이션 전 `readyz` 503 → 뒤 200), 테넌트 첫 쓰기 경합(두 스레드 → 테넌트 행 1·이력 2, PostgreSQL·MySQL), MySQL upsert는 `unique_fields` 없이·유일 색인 둘 확인, 다른 제약 `IntegrityError`는 삼키지 않음, 감사 실패 → 변경 0·감사 행 1(호출당), 감사 미설치 → 이력만, 바깥 롤백 → 다음 `get()`이 옛 값, 쓰기 뒤 스냅숏 전체 버림(중첩·자식 task) / 구독 — 입구 표, 키 직렬화·NULL·동시 INSERT(PostgreSQL·MySQL), 수신 기한(400일·기준 시각), 처리 기록 삭제 없음, 효과 입구 가드(헬퍼 경유) / 전화번호 — 벡터(괄호·무구분·050x 11·12자리·왕복), 채널 정책 우선순위·대체 재검사·옛 휴대, 멱등 키 호환, `OptOut` 병합 대조·비가역, 입구 표.

**범위 밖**: 출구 프록시 경유(`OUTBOUND.PROXY`), 운영 설정의 비밀 값·화면 편집기(관리 UI는 M8이 나중에), 구독 사건 다시 재생(지난 사건을 새 그룹에 흘리기), 바깥 사건의 최초 수신 시각 표(⑤ 보장 범위 ⓒ — 후속), 나라별 번호 규칙 검증.

**기존 결함(이 절에서 고치지 않음 — 별도 이슈)** — 지금 코드에 이미 있는 구멍이다. 이 절은 호환 벡터로 지금 결과를 찍어 두기만 하고(전이표도 지금 조건 그대로 — 더 엄격한 조건을 넣지 않는다), 고치는 일은 각 이슈에서 한다.

| # | 자리 | 결함 |
|---|---|---|
| E1(#80) | `core/worker.py` `run_once`·`_retry` | 다시 집힌 행의 `lookup`이 예외(일시 조회 실패)를 내면 처리기 예외 길로 `_retry` → `pending`이 되고, 다음 집기는 `pending`을 새 행으로 보아 재조회 없이 `send`한다 — 앞 시도가 닿았으면 중복 발송 |
| E2(#81) | `core/worker.py` `claim`·`_mine`, `jobs/runner.py` 같은 꼴 | 묶음 집기의 `now`를 한 번만 얻고 행을 차례로 처리해, 뒤쪽 행은 임대가 끝난 뒤 보내기 전 재확인 없이 보낸다(그 사이 다른 워커가 다시 집으면 둘 다 보냄). `_mine`이 `locked_until`을 보지 않아 만료 뒤 늦은 주인이 쓸 수 있다 |
| E3(#82) | `sheets/importing.py` `commit`·`_release` | 확정 끝 쓰기(`job.save()`)·되돌림·실패 쓰기(`_release`)가 PK 저장이라 상태·임대 주인 조건이 없고 줄 저장에도 주인 조건이 없다 — 확정이 `COMMIT_LEASE`(10분)를 넘기면 다시 잡은 확정과 늦은 확정이 둘 다 줄을 저장할 수 있다 |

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
| 보호 규칙 | ① 위임 상한: 역할을 배정하거나 역할의 스코프를 고칠 때, 결과 스코프가 편집자 자신의 실효 스코프의 부분집합이어야 한다. ② 자기가 가진 역할의 스코프 편집 금지(자기 역할 배정·해제도 금지). ③ `tenant=null` 전역 역할·`system` 역할은 화면에서 수정 금지(복제만). ④ owner 역할은 owner만 배정·해제. ⑤ 마지막 owner 강등·삭제 금지 — 강등·삭제·멤버십 비활성은(되살리기 `enable_membership` 은 비활성과 같은 ②·④ 입구를 공유하고 활성 owner 가 늘기만 하므로 ⑤ 는 걸리지 않는다) 같은 테넌트의 owner 배정 행 전체를 `SELECT … FOR UPDATE`로 잠근 뒤 남은 활성 owner 수를 세서 1 미만이면 거부(두 owner가 동시에 서로를 강등해도 하나는 실패). |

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
| `resource_server` | 외부 IdP(고객 사내 IdP, 또는 샌드코프 사이트면 사내 인증 서버)의 토큰만 검증 |

| 규약 | 내용 |
|---|---|
| `ExternalIdentity` | `user`, `provider`(kakao·naver·google), `provider_sub`(카카오 회원번호, 네이버 `response.id`, 구글 `sub`), `email`, `email_verified`, `display_name`, `linked_at`. (provider, provider_sub) 유일. 자동 병합 없음. |
| 제공자 기능 | `ProviderCaps` 선언: google `oidc=True, pkce=True, nonce=True`(ID 토큰 RS256·`iss`·`aud`·`exp`·`nonce` 검증), kakao `oidc=False, pkce=True`(접근 토큰 → 사용자 API), naver `oidc=False, pkce=False`(state + 접근 토큰 → `/v1/nid/me`의 `response.id`). OIDC가 아닌 제공자는 nonce·ID 토큰 단계를 건너뛰고, 프로필 응답의 `resultcode`·필수 필드로 검증. |
| `FederatedSubject` | `resource_server` 모드: 외부 토큰의 `(iss, sub)` 쌍 → 내부 `user` 매핑, `(iss, sub)` 유일. issuer는 설정의 허용 목록만(`TRUSTED_ISSUERS: [{iss, jwks_uri, audience, tenant_claim}]`). 다른 issuer의 같은 `sub`는 다른 사람. 매핑이 없으면 `on_first_federated_login`(기본: 거부)로 정한다. 사람이 없는 외부 클라이언트 토큰(`sub`가 클라이언트)은 `FederatedClient(iss, client_id)` → 서비스 역할(M1 클라이언트 주체). |
| `OAuthClient` | `client_id`, `secret_hash`, `type`(confidential·public), `redirect_uris[]`, `allowed_scopes[]`, `metadata_url`(CIMD), `first_party`(동의 생략) |
| `AuthorizationCode`·`Consent`·`RefreshTokenFamily`·`SigningKey` | 사내 인증 서버 원형. 키 회전 시 옛 키 JWKS에 유지. 서명: 액세스 토큰은 EdDSA(Ed25519) 기본, **ID 토큰은 RS256 필수**(OIDC Core 15.1 — OP 필수 구현) + EdDSA 선택. 클라이언트별 `id_token_signed_response_alg`(기본 RS256). 키는 알고리즘마다 활성 1개. |
| 토큰 | 액세스 JWT 10분(`iss`, `sub`, `aud`=요청한 `resource`의 정규 URI, `scope`, `client_id`, `tenant`, `jti`, `iat`, `exp`). ID 토큰(요청 스코프에 `openid`가 있을 때만, 토큰 엔드포인트에서만): `iss`, `sub`, `aud`=`client_id`, `exp`, `iat`, `auth_time`, `nonce`(요청에 있었으면 그대로), RS256이면 `at_hash`. 액세스 토큰을 ID 토큰으로, ID 토큰을 액세스 토큰으로 받지 않는다(`typ` `at+jwt` 구분). 리프레시 불투명 30일·회전·재사용 감지 시 패밀리 폐기. |
| `resource` 결속 | authorize와 token 요청 모두 `resource`(RFC 8707) 필수 — 둘이 다르면 `invalid_target`. 등록된 `Resource`만 허용. 발급 토큰의 `aud`는 그 하나. 자원 서버(MCP 포함)는 `aud`가 자기 정규 URI가 아니면 401 `invalid_token`. 받은 토큰을 다른 상류 API로 넘기지 않는다(token passthrough 금지). |
| 회수 | 즉시 회수(다음 요청부터): 동의 철회·멤버십 정지·사용자 비활성·클라이언트 정지 → 해당 리프레시 패밀리 폐기 + **grant 판 번호**: `GrantVersion(user, client, tenant, version)` — 액세스 토큰에 발급 시점 판을 `gv` 클레임으로 넣고, 회수는 `version += 1`. 발급과 회수는 같은 행을 `SELECT … FOR UPDATE`로 잠가 직렬화한다(발급이 판을 읽은 뒤 회수가 올리면 그 토큰은 낮은 판이 된다). 자원 서버는 `gv` ≠ 현재 판이면 거부(판은 오르기만 하므로 `<` 와 같다) — 시각 비교를 쓰지 않으므로 같은 시각(초 단위 `iat`) 발급·회수에도 빈틈이 없다. 같은 키트 안의 자원 서버는 이 표를 직접 보므로 유예 0. 외부 자원 서버는 액세스 토큰 수명(10분)이 최대 유예. 유출 키: `kit_keys revoke <kid>` → JWKS에서 즉시 빼고 그 kid로 서명한 토큰 전부 거부, 키트가 발급한 토큰은 `JwksCache` 를 거치지 않고 DB 의 서명 키를 바로 읽어 회수가 다음 요청부터 걸린다(유예 0, 바깥 issuer 만 `JwksCache`). 정상 회전은 옛 키 유지. |
| 비밀 저장 | 클라이언트 비밀: Django 비밀번호 해시. 인가 코드·리프레시 토큰·서명 링크 토큰·OTP·확인 코드: SHA-256(HMAC, 서버 비밀) 해시만 저장(사내 인증 서버 `code_hash`·`token_hash` 방식). 서명 개인키: `KIT_KEY_ENCRYPTION_KEY`로 암호화해 저장(사내 인증 서버 `private_key_encrypted` 방식), 메모리 밖으로 내보내는 API 없음. 로그·감사·오류 응답에 토큰·코드·비밀값을 남기지 않는다(M0 `secret` 필드 + 로그 필터 시험). |
| CIMD 조회 | `metadata_url`은 https만. 조회는 전용 fetcher: 리다이렉트 자동 추종 끔·각 단계마다 다시 검사(최대 3단계), 이름을 한 번 해석해 그 IP로 연결(DNS 재결속 방지), 사설·루프백·링크 로컬·CGNAT·IPv6 ULA/링크 로컬·IPv4 매핑 IPv6 거부(수동 문자열 검사 대신 `ipaddress` 객체 판정), 연결 3초·전체 5초, 본문 64KB 상한, `Content-Type: application/json`만, 문서의 `client_id`가 URL과 정확히 같아야 함, 캐시는 HTTP 캐시 헤더(최대 24시간). 이 fetcher를 코어 관문 M0.2 ③(`public` 전송기, `Limits.METADATA`)으로 뽑아낸다 — 소셜·JWKS 호출도 같은 관문(설정 출처는 `configured` 전송기). |
| 엔드포인트 | `/oauth/authorize`(PKCE S256 필수), `/oauth/token`, `/oauth/revoke`, `/oauth/userinfo`, `/oauth/jwks.json`, `/.well-known/openid-configuration`, `/.well-known/oauth-authorization-server`, 보호 자원마다 `/.well-known/oauth-protected-resource/<경로>` |
| 로그인 | 비밀번호(Django 해시) + 선택 TOTP, 로그인 실패 잠금(5회/15분), 소셜 state(전 제공자)·PKCE·nonce(제공자 기능에 따라)·600초(원본 키트 `login` 이식) |
| 세션 경계 | 로그인 성공 시 세션 ID 재발급. 로그아웃은 POST만(CSRF 검사), 세션 삭제. 비밀번호 재설정: 메일 링크 토큰(해시 저장·30분·1회) → 바꾸면 그 사용자의 다른 세션 전부 끊고 리프레시 패밀리 폐기. 재설정 요청 응답은 계정 존재 여부와 무관하게 같음. 계정 연결·해제·비밀번호 변경·TOTP 끄기는 최근 인증(10분 이내) 필요, 아니면 재인증. 세션 쿠키 기반 쓰기 요청(POST·PUT·PATCH·DELETE)은 Django CSRF 필수, Bearer 요청은 CSRF 면제(쿠키를 읽지 않는다 — 한 요청에 세션과 Bearer가 함께 오면 400). 쿠키 `Secure`·`HttpOnly`·`SameSite=Lax`. |
| 이벤트 | `auth.login.succeeded`, `auth.login.failed`, `auth.identity.linked`, `auth.token.reuse_detected`, `auth.consent.granted`, `auth.consent.revoked`, `auth.key.revoked`, `auth.password.reset` |

**Django**: `kit_auth`. 설정 `SANDCORP_KIT["AUTH"] = {"MODES": [...], "ISSUER": "https://<고객 도메인>", "PROVIDERS": {"kakao": {"client_id": ..., "client_secret": ...}, ...}}`. 인가 서버는 authlib. 확장 지점 — `on_first_social_login(identity) -> user`(가입 정책), `extra_claims(user, client)`, `consent_template`. `manage.py kit_clients add|allow-scope`, `kit_keys rotate`.
**Spring**: `kit-auth` — Spring Authorization Server + Spring Security OAuth2 Client(카카오·네이버 등록 프리셋). 설정 OIDC 제공자(`PROVIDERS[<이름>].type = "oidc"`)·`ALLOW_SOCIAL_LOGIN` 은 Spring 미구현.
**시험 기준**: 가짜 제공자 셋으로 첫 로그인·연결·해제(마지막 신원 해제 거부) — 가짜 네이버는 ID 토큰 없이 프로필 API만 / 같은 `sub`, 다른 `iss` 두 토큰이 서로 다른 사용자로 매핑, 허용 목록 밖 issuer 거부 / PKCE 없는 요청·다른 redirect_uri·코드 재사용 거부 / `resource` 벡터: authorize와 token의 `resource`가 다르면 `invalid_target`, 자원 A용 토큰으로 자원 B(MCP) 호출 401 / ID 토큰: `openid` 없으면 미발급, RS256 서명·필수 클레임·nonce 그대로, 액세스 토큰을 ID 토큰 자리에 내면 거부 / 리프레시 재사용 → 패밀리 폐기, 같은 리프레시로 동시 요청 2건 → 하나만 성공하고 다른 하나는 재사용 감지 / 동의 철회·멤버십 정지 → 키트 내부 자원 서버에서 다음 요청 401, `FixedClock` 같은 시각에 발급 → 회수 → 그 토큰 거부, 발급·회수 동시 실행(PostgreSQL 3라운드×12스레드=36회, MySQL 1라운드×12회)에서 회수 뒤 살아남는 토큰 0 / 키 회전 뒤 옛 토큰 만료까지 검증, `revoke`한 kid 토큰은 즉시 거부, JWKS 조회 실패 중에는 캐시된 키로 계속 검증(원본 키트 규칙) / CIMD fetcher: 사설·IPv6 ULA·169.254 주소, 공개→사설로 리다이렉트, 64KB 초과, 5초 초과를 모두 거부 / 로그아웃 GET 거부, CSRF 없는 세션 POST 403, 비밀번호 재설정 뒤 다른 세션 끊김 / 로그·오류 응답에 토큰 문자열 없음 / claude.ai CIMD 클라이언트 고정본(claude.ai 공개 메타데이터 문서를 `spec/vectors/auth/cimd/claude-ai.json`으로 저장, fake fetcher가 제공)으로 authorize→token→MCP 호출 자동 시험 — 실제 claude.ai 커넥터 수동 시험은 공개 주소가 생긴 뒤 L05 / 원본 키트 검증 벡터 통과.
**범위 밖**: 동적 클라이언트 등록(DCR), SAML, 패스키, 애플 로그인(확장 지점으로 제공자 추가는 가능), 본인인증(PASS).

### M3 MCP 래퍼

**목적**: 서비스 함수·모델을 MCP 도구로 내놓고, 스코프로 도구를 거르고, 모든 호출을 감사한다.

| 규약 | 내용 |
|---|---|
| 전송 | Streamable HTTP 한 엔드포인트(기본 `/mcp`), 규격 판 `2025-11-25`(지원 목록 `["2025-11-25", "2025-06-18", "2025-03-26"]`). POST 한 메시지 → JSON 한 답(SSE 응답 안 함). 요청: `initialize`·`ping`·`tools/list`·`tools/call`. 알림(`notifications/initialized` 등)·응답만 담긴 POST는 받아들이면 202 본문 없음. GET은 서버발 SSE를 내지 않으므로 405, DELETE도 405(세션 ID를 쓰지 않는다 — `Mcp-Session-Id` 미발급). JSON-RPC 배치는 판에 따라: `2025-03-26`(배치 수신 MUST — 그 판 규격 「Batching」)이면 배열의 요청마다 처리해 응답 배열(알림만이면 202), 그 뒤 판(배치가 빠진 2025-06-18·2025-11-25)이면 400. 판은 `MCP-Protocol-Version` 헤더(없으면 2025-03-26 간주)로 정하고, `initialize`는 배치에 넣을 수 없다(400), 본문 상한 1MB 초과 413. `Origin` 헤더가 있으면 허용 목록(설정)과 비교해 다르면 403. `MCP-Protocol-Version` 헤더가 없으면 `2025-03-26`으로 간주, 지원 목록 밖이면 400. `initialize`는 클라이언트가 낸 판을 지원하면 그대로, 아니면 지원하는 최신 판으로 답한다. 무상태 서버라 `initialized` 전 요청도 거부하지 않는다(규격상 클라이언트 의무). JSON-RPC 오류는 HTTP 200 + `error`, 도구 실패는 `result.isError`. 인증 실패는 401 + `WWW-Authenticate`(M2), `aud`가 이 서버가 아니면 401. 사내 업무 앱 `views.py`가 이미 이 동작(202·405·400·413)이라 그대로 옮긴다. |
| `Tool` | `name`, `description`, `args`(JSON Schema), `scope`, `confirm`(bool), `annotations`(readOnly·destructive·idempotent), `handler(ctx, args)` |
| 쓰기 경로 | 모든 쓰기 도구의 handler는 업무 서비스 함수(`services.<자원>.<동작>(principal, ...)`)를 부른다. 모델 `save()`를 직접 부르는 handler는 등록 오류. |
| `ToolContext` | `principal`, `tenant`, `clock`, `request_id` |
| 목록 거르기 | `tools/list`는 실효 스코프로 부를 수 있는 도구만. `tools/call`도 다시 검사. |
| 2단계 확인 | `confirm=True` 도구는 첫 호출에서 미리보기 + `confirm_token`(도구·테넌트·`user_id`·인자 해시에 묶인 HMAC, 300초, 1회). 같은 인자로 토큰을 실어 다시 부르면 실행. 이것은 **재확인**(모델이 미리보기를 사용자에게 보이도록 유도)일 뿐 사람 승인 증거가 아니다 — 같은 클라이언트가 즉시 다시 부를 수 있다(사내 업무 앱 `confirm.py` 주석과 같은 한계). 낮은 위험(되돌릴 수 있는 수정)에만 쓴다. |
| 사람 승인 필요 도구 | `approval="human"` 도구(삭제·발송·결제·환불·역할 변경 기본값)는 MCP에서 직접 실행하지 않는다. 호출하면 M5 `Proposal`(요청자 = 그 사용자, 경로 `mcp`)을 만들고 `{"status": "pending_approval", "proposal_id"}`를 돌려준다. 승인은 MCP·API 토큰으로는 못 하고 키트 웹 세션(최근 인증 10분 이내)에서 요청자가 아닌 사람만 한다. 실행은 승인 기록이 있을 때 M5가 한다. |
| 모델 도구 묶음 | `ModelToolset(model, list_spec, scopes={"read": ..., "write": ...}, write_fields=[...], service=<서비스 모듈>, actions=[...])` → `list_<복수>`, `get_<단수>`, `create_`, `update_` 자동 생성 — 읽기 필드·공개 규칙은 `list_spec` 이 정한다(따로 `fields` 를 받지 않는다). 삭제는 자동으로 만들지 않고 `actions` 로 명시한다. `create_`·`update_`는 `write_fields`(필드별 허용 목록, 기본 빈 목록 → 쓰기 도구 안 만듦)만 받고 `service.create/update`를 거친다 — 상태·금액·FK 같은 필드는 허용 목록에 넣지 않고 전용 `actions`(서비스 함수의 상태 전이)로만. 서비스가 없으면 쓰기 도구를 만들지 않는다. 출력은 M0 「필드 공개」. 목록은 M0 목록 규약, 쪽 넘김은 M0의 keyset `cursor`. |
| 감사 | 호출마다 `audit` 1건: 도구·인자(`secret` 제거, privacy 마스킹)·결과(ok·tool_error·denied·confirm_issued·proposal_created)·소요 ms. 출처 `mcp`. 거부(denied)는 M4 보안 기록. |
| 자기 승인 금지 | 승인 판정은 M5 규칙(`user_id` 기준). MCP에는 승인 도구가 없다. |

**Django**: `kit_mcp`. `@tool(name=..., scope=..., args=PydanticModel, confirm=False, approval=None)`(Registry `TOOLS`, M0.1), `kit_mcp.urls`. 프로토콜은 도구 handler 를 트랜잭션으로 감싸지 않는다 — 원자성은 업무 서비스 함수가 맡는다(바깥 롤백이 같은 연결의 보안 기록까지 지우지 않게). 확장 지점 — 도구 등록, 결과 직렬화기, 서버 이름·설명. `manage.py kit_mcp_tools`(도구·스코프 표 출력, 인가 서버 스코프 등록과 맞춰 본다).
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
| `LlmProvider` | `complete(LlmRequest) -> LlmResponse`. 요청: `model`, `system`, `messages`, `tools`, `max_tokens`, `temperature`, `response_schema`(JSON 출력). 응답: `text`, `json`, `tool_calls`, `usage(in, out, cached)`, `model`, `latency_ms`. Slot `ai.provider`(M0.1, keyed — 키는 경로가 부르는 제공자 이름, `per_tenant` 아님): 어댑터 anthropic·openai·fake(HTTP만, SDK 없음). HTTP는 M0.2 ③ 관문(운영자 전송기, `Limits.LLM`). |
| 용도 경로 | `ROUTES = {"summary": "anthropic:claude-…", "classify": ...}` — 코드는 용도 이름만 부르고 모델은 설정에서 바꾼다. 실패 시 대체 모델 목록. |
| `PromptVersion` | `key`, `version`, `system`, `template`(변수 `{{ }}`), `params`, `output_schema`, `active`, `created_by`. 판은 바꾸지 않고 새로 더한다. 실행이 판을 기록한다. |
| `AiRun` | `id`, `tenant`, `purpose`, `prompt_version`, `provider`, `model`, `input_ref`(대상), `input_digest`, `output`, `usage`, `cost_usd`(M17 합침 — 달러), `usage_reservation`(M17 예약, 널), `latency_ms`, `status`(pending·ok·error·refused·budget_exceeded — `pending`은 예약됨·호출 중), `principal` 상태는 M0.2 ② 전이표. |
| 비용 | 단가표·월 한도·예약/정산은 M17 이 갖는다(`USAGE["PRICES"]`, 규칙 `ai.monthly.cost` — 아래 「M17 합침」). 호출 전 `usage.reserve(principal, call_type="ai.<용도>", model="<제공자>:<모델>", amounts=Amounts(requests=1, tokens=입력 추정 + max_tokens, cost_usd=최대 비용), subject=…)` — 최대 비용 = 입력 토큰 추정 × 입력 단가 + `max_tokens` × 출력 단가(지금 계산 그대로, 달러·소수 6자리 올림)이고 맞는 카운터를 조건부 UPDATE 로 올린다(M17 「카운터와 넘침 없음」). 넘으면 `budget_exceeded` `AiRun` 행(호출 0)과 `AiBudgetExceeded`. 끝나면 `usage.settle(reservation, usage)` 로 실제 usage 를 정산한다. 실패해도 제공자가 과금한 usage 가 있으면 그만큼 정산, 응답 없이 끊기면(`effect=possible`) `charge_reserved=True` 로 최대 비용을 확정, 요청이 나가지 않았으면(`effect=none`) `release`. 대체 모델로 넘어가면 새로 예약. 월 경계를 넘긴 호출은 예약한 달에 정산(예약이 어느 카운터에 얼마를 잡았는지 `holds` 로 기억한다). 15분 넘게 정산 안 된 예약은 M17 `usage.expire` 가 예약액으로 확정하고 `usage.reservation.expired` 신호로 `AiRun` 을 `error` 로 닫는다. 원화는 표시 때만 `DISPLAY_KRW_PER_USD` 로 곱한다. |
| 개인정보 | 보내기 전 privacy 마스킹 훅(용도별 켜기). 입력 원문 저장은 설정(기본 해시만). |

**M17 합침 — 월 예산의 이전** (대표 결정 ②): 월 예산과 그 한도는 M17 로 옮겨 갔다. ai 는 `usage.reserve`/`settle`/`release` 를 부르는 쪽이 되고(위 「비용」), `AiBudget` 표·`MONTHLY_LIMIT_KRW`·`AI["PRICES"]`·`KRW_PER_USD`·`BUDGET_TZ` 는 없어진다(옛 키가 남아 있으면 시작 점검 `kit_ai.E301` — 한도 값은 M17 규칙 `ai.monthly.cost` 로, 단가는 `USAGE["PRICES"]` 로 옮긴다). 이 규칙은 `kit_ai` 가 코드로 선언하고(테넌트·월·`cost_usd`·hard·`call_types=["ai.*"]`, 기본값 USD 36 = 옛 기본 50,000원 ÷ 1,400 올림 — 열린 질문) 앱은 `USAGE["RULES"]`·테넌트별 `UsageLimit` 로 바꾼다. `AiRun.cost_krw`·`reserved_krw` 는 `cost_usd`·`usage_reservation`(FK, 널)으로 바뀌고, `GET /kit/ai/budget` 은 같은 경로에서 `{"month", "limit_usd", "spent_usd", "reserved_usd"}` 와 표시 환산 `limit_krw`·`spent_krw`·`reserved_krw`(`DISPLAY_KRW_PER_USD` 가 있을 때만)를 낸다. 한도 거부는 지금처럼 `AiRun` `budget_exceeded` 행(`error_code` = `usage_limit:<rule_key>`)과 `AiBudgetExceeded` 로 돌아가고, `AiBudgetExceeded` 는 M17 `UsageLimitExceeded` 의 하위가 되어 `Retry-After`(창 끝까지)가 더해지며 `extra` 는 `rule`·`window`·`ai_run` 이다. `ai.settle_stale` 주기 작업은 없어지고 M17 `usage.expire` 와 `usage.reservation.expired` 구독이 대신한다. 사용량 앱(`kit_usage`)이 `INSTALLED_APPS` 에 없으면 시작 점검 `kit_ai.E302`.

| 항목 | 내용 |
|---|---|
| 마이그레이션 순서 | `migrate` 한 번에 다섯 개가 의존 순서대로 돈다. ① `kit_usage` 표 마이그레이션(U01·U03·U04 가 나눠 더함 — 표 넷). ② 이전 상태 표 `UsageMigration`(U06 — 테넌트마다 한 행: 비율·상태 `copying`·`done`·`aborted`·지문)은 `kit_usage` 가 아직 배포 전이라 새 파일(`<n>_migration_state`) 대신 ① 의 `0001_initial` 에 합쳤다(표 다섯). ③ `kit_ai.0006_usage_link`(스키마): `AiRun.cost_usd`(`Decimal(14, 6)`, **`NOT NULL db_default 0`** — 롤링 배포 중 옛 코드의 INSERT 가 깨지지 않게 U05 가 널 대신 골랐다. 그래서 「아직 안 옮긴 행」은 `cost_krw > 0 AND cost_usd = 0` 이다)·`AiRun.usage_reservation`(FK, 널, PROTECT)을 더한다. 옛 칸·표는 그대로. ④ `kit_ai.0007_usage_from_ai`(데이터, 되돌릴 수 있음 — 아래. `kit_ai` 앱의 마이그레이션이라 `kit_usage` 는 `kit_ai` 에 기대지 않는다 — 의존: `kit_ai.0006`·`kit_usage.0001`). ⑤ `kit_ai.0008_drop_krw`(스키마 + 가드): 먼저 가드(`cost_usd` 가 비어 있는(`cost_krw > 0 AND cost_usd = 0`) `AiRun` 이 있거나 `AiBudget` 행에 맞는 카운터가 없거나 아래 「옛 쓰기 흔적」 검사에 걸리면 남은 수를 적어 `RuntimeError` 로 멈추고 아무것도 지우지 않는다) → `cost_krw`·`reserved_krw` 제거·`AiBudget` 삭제(`cost_usd` 는 ③ 에서 이미 `NOT NULL default 0`). `kit_ai` 없이 `kit_usage` 만 쓰는 설치에는 이전이 없다(`kit_usage` 마이그레이션은 `kit_ai` 에 걸리지 않는다 — 나중에 `kit_ai` 를 더해도 이력이 어긋나지 않는다). |
| 데이터 이전(④) | ⓐ **시작 가드** — 쓰기 전에 전부 확인하고 하나라도 걸리면 `RuntimeError` 로 멈춘다(아무 표도 안 바뀐다): 환산 비율이 정해질 것(아래), 옛 pending 예약이 없을 것(`status=pending AND settled_at IS NULL` 인 `AiRun` 이 0, 모든 `AiBudget.reserved` 가 0), 대상 카운터 `ai.monthly.cost` 가 아직 없을 것(있으면 새 코드가 이미 돈 것 — 이 이전의 `copying` 상태 행이 이미 있는 재개만 예외, `aborted` 행이 있으면 멈춤). 앱은 옛 writer 를 멈추고 pending 을 배출·정리한 뒤 다시 `migrate` 한다. ⓑ 옮길 행이 있으면(없으면 ⓐ–ⓔ 없이 지나간다) `AiRun`·`AiBudget` 행이 있는 테넌트마다 이전 상태 행을 만든다(`status=copying`, 비율, 옛 쓰기 지문 — 아래). ⓒ `AiRun`: `cost_usd = ceil6(cost_krw / 비율)` — 행마다 `UPDATE … WHERE pk = :pk AND cost_usd = 0`(위 ③ — 비어 있음은 `cost_usd = 0`), 값은 Python 에서 `Decimal` 로 계산한다(DB 마다 나눗셈·반올림이 달라 DB 식으로 나누지 않는다 — 키 순서로 1,000행씩 끊어 커밋). ⓓ `AiBudget(테넌트, 월)` 마다 카운터 `ai.monthly.cost`(`scope_key="-"`(`NONE_KEY`), `window_key` = 그 달, `used = ceil6(spent / 비율)`, `reserved = 0`)를 `get_or_create` 로 만든다. ⓔ 상태 행을 `done` 으로. 옛 pending 을 새 예약으로 잇는 길은 없다 — 정산을 끝낸 뒤에 옮긴다(롤링 이전은 다음 판 후보). |
| 환산 비율의 출처 | `USAGE["MIGRATE_KRW_PER_USD"]`(0 보다 큰 `Decimal`)가 먼저이고, 없으면 settings 에 **명시된** `AI["KRW_PER_USD"]` 다. 코드의 기본값 1400 은 쓰지 않는다(옛 설정이 없던 앱도 비율을 눈으로 확인하고 적게 한다). 표시용 `DISPLAY_KRW_PER_USD` 와 별개 설정이다(표시 환율을 나중에 바꿔도 이전 값은 안 바뀐다). 올림은 USD 소수 6자리, 비율은 소수 6자리까지(상태 행 칸). **비율은 100 이상**이어야 한다 — KRW 4자리 올림 한 단계(0.0001)가 1 마이크로달러 이하여야 「왕복마다 행당 최대 1 마이크로달러」 계약이 성립하므로, 밑이면 이전을 시작하기 전에 `KitConfigError`(아무것도 쓰지 않음). **정한 비율은 ⓑ 에서 이전 상태 행에 저장하고, 재개·되돌리기는 저장된 비율만 쓴다**(설정을 다시 읽어 바꾸지 않는다). 설정에 비율이 있는데 저장된 것과 다르면 멈춘다 — 설정을 저장된 값으로 되돌려 재개하거나, 이전을 되돌린 뒤 새 비율로 다시 한다. 설정에 비율이 없으면(나중에 지운 경우) 저장된 값을 쓴다. 이전 상태 행이 없는 되돌림(새 설치에서 쌓인 USD 값을 원화로 되돌리는 경우)은 설정 비율이 필요하고 없으면 멈춘다. |
| 행이 있는데 비율이 없으면 | 옮길 행이 하나라도 있으면(`AiBudget` 행, 또는 `cost_krw`·`reserved_krw` 가 0 이 아닌 `AiRun`) ⓒ 를 쓰기 전에 `RuntimeError`(「옛 ai 데이터 N행을 옮기려면 `USAGE["MIGRATE_KRW_PER_USD"]` 가 필요하다」)로 멈춘다 — 비율을 추측해 채우지 않고 아무 표도 안 바뀐다(`migrate` 는 ③ 까지 적용된 채 ④ 앞에서 서 있고 비율을 넣고 다시 `migrate` 하면 이어진다). 비율이 0 이하·숫자가 아니어도 같다. 옮길 행이 없으면(새 설치·AI 를 안 쓴 설치) 비율 없이 지나간다. |
| 멈춘 배포 전용 · 옛 쓰기 흔적 | 이전은 **멈춘 배포에서만** 한다. 배포 절차: ① 옛 코드의 쓰기를 멈춘다(ai 호출·`ai.settle_stale` 워커 포함) ② 옛 pending `AiRun` 이 정산될 때까지(또는 `ai.settle_stale` 로 만료시켜) 배출한다 ③ 쓰기 정지를 유지한 채 DB 덤프를 뜬다(복구의 기준 시점) ④ `migrate` ⑤ 새 코드를 띄운다. 옛 코드와 새 코드가 같은 DB 에 동시에 쓰는 롤링 배포는 지원하지 않고, 가드가 흔적으로 잡는다: ⓐ 시작 가드(위)가 옛 pending·`AiBudget.reserved ≠ 0` 을 막고, ⓑ 에서 **옛 쓰기 지문**(테넌트별 `AiRun` 의 `cost_krw`·`reserved_krw` 합과 0 이 아닌 행 수, `AiBudget` 의 `spent`·`reserved` 합 — 새 코드는 옛 칸을 쓰지 않으므로 옛 writer 만 이 값을 바꾼다)을 상태 행에 저장한다. ⑤ 삭제 직전에 **같은 검사를 한 번 더** 한다(옛 pending 없음·`reserved = 0`·지문이 저장값과 같음) — 어긋나면 멈추고 아무것도 지우지 않는다. **자동 복구는 없다**: ⑤ 의 가드는 `atomic = False` 마이그레이션이라 먼저 `UsageMigration` 상태를 `aborted` 로 적어 커밋한 뒤 `RuntimeError` 를 내고(KRW 원본·④ 가 만든 USD 산출물은 그대로), 이후 `migrate` 는 `aborted` 를 보고 지문을 다시 잡지 않은 채 같은 오류로 계속 멈춘다. **복구 절차**(문서 한 단락): 옛 writer 를 멈추고 pending 을 배출한 뒤 쓰기 정지 상태에서 `migrate` 앞에 뜬 DB 덤프로 되돌리고 처음부터 다시 한다 — 그 덤프 뒤에는 쓰기가 없었으므로 되돌려도 잃는 정산이 없다. 앱은 쓰기를 멈춘 뒤, `migrate` 앞에 덤프를 뜬다(멈추기 전에 뜬 덤프는 복구에 쓰지 않는다). 이어 돌리기: 멈춘 뒤 다시 돌려도 이미 채운 값을 덮지 않는다 — ⓒ `cost_usd = 0` 일 때만, ⓓ `get_or_create`(재개일 때 이미 있는 카운터는 이 이전이 만든 것). 뒤 방향은 `cost_krw` 가 0 일 때만 채우고, 같은 (테넌트, 월) `AiBudget` 행이 이미 있으면 덮지 않고 멈춘다. |
| 되돌리기 | `migrate kit_ai 0005` 가 ⑤ → ④ → ③ 순서로(② 의 상태 표는 마지막에) 되돌린다. ⑤ 되돌림은 칸·표를 다시 만든다(값 0·빈 표). ④ 되돌림: **저장된 비율**을 쓴다(위 「환산 비율의 출처」 — 설정이 저장된 것과 다르면 멈춤) → 열린 `ai` 예약이 있으면 멈춘다(진행 중 호출 — `kit_usage expire` 로 비운 뒤 다시) → `AiRun.cost_krw = ceil4(cost_usd × 비율)`(`cost_krw = 0 AND cost_usd > 0` 일 때만) → 카운터 `ai.monthly.cost` 마다 `AiBudget(spent = ceil4(used × 비율), reserved = 0)` → **옮긴 것만** 지운다: `AiRun.usage_reservation` 을 비우고 `ai.monthly.cost` 카운터·`ai` 예약·이전 상태 행을 삭제(다른 규칙의 카운터는 그대로). ③ 되돌림은 칸을 지운다. 되돌림은 비상 길이고 정본 복구는 덤프다. 왕복(KRW → USD → KRW)은 근사다: 원화는 큰 쪽으로만 비율 × 10⁻⁶ + 10⁻⁴ 원 이내(비율 1,400 이면 약 0.0015 원)로 틀리고, 다시 앞으로 돌린 값은 **왕복마다 행당 최대 1 마이크로달러 올림 오차**가 난다(산출값 보존 장치는 두지 않는다) — 시험이 이 한도를 단언한다. |
| 실행 시험 | `django/tests/ai/test_usage_migration.py` — 실제 DB(PostgreSQL·MySQL·SQLite)에서 `MigrationExecutor` 로 `kit_ai 0005` 상태에 행을 심고 앞뒤로 돈다. ⓐ 정산 끝난·`budget_exceeded` `AiRun` 과 `AiBudget`(이번 달·지난달)이 비율 1400 으로 USD 가 되고 카운터 `used`·`reserved = 0` 이 맞음 ⓑ 행 있음 + 비율 없음 → `RuntimeError`·쓰기 0, 행 없음 → 통과, 비율 0·문자열 → 오류 ⓒ 옛 pending `AiRun`(또는 `AiBudget.reserved ≠ 0`)이 있으면 멈춤·쓰기 0, 대상 카운터가 이미 있으면(상태 행 없음) 멈춤·쓰기 0 ⓓ 비율이 상태 행에 저장되고, 재개·되돌림은 설정 비율이 바뀌어도(다르면 멈춤, 지웠으면 저장값) 저장된 비율로 계산 ⓔ 이어 돌리기 — `cost_usd` 일부가 채워졌고 카운터 하나가 이미 있는 `copying` 상태에서 덮지 않고 나머지만 채움 ⓕ ⑤ 직전 검사 — `cost_usd` 가 비어 있으면 멈추고 표가 그대로 남음, 그리고 ④ 완료 → 옛 행·예산(`AiRun`·`AiBudget`)을 바꾸거나 pending 을 만듦 → ⑤ 멈춤(`UsageMigration` 이 `aborted`) → KRW 원본·USD 산출물 그대로 → 다시 `migrate` 해도 계속 멈춤 ⓖ 되돌림 — 오차 한도 안에서 `cost_krw`·`AiBudget` 복원, 열린 예약이 있으면 멈춤, `ai` 몫 카운터·예약·상태 행만 지워지고 다른 규칙 카운터는 남음, 다시 앞으로 → 행당 최대 1 마이크로달러 올림(실제 열 삭제·재생성 그래프로 왕복, 비율 1399.99), `kit_usage` 마이그레이션이 `kit_ai` 에 기대지 않음. 시험 하나 CPU 1.0초 안(행은 수십 개). |
| 앱이 해야 할 것 | `CHANGELOG.md` 「올릴 때」 에 적는다(U08): 배포 순서(옛 writer 중지·pending 배출 → 쓰기 정지 유지 → DB 덤프 → `migrate` → 새 코드 — 롤링 배포 안 됨, 이전이 `aborted` 로 멈추면 쓰기를 멈춘 채 그 덤프로 되돌리고 처음부터 다시), 옛 설정 키(`MONTHLY_LIMIT_KRW`·`AI["PRICES"]`·`KRW_PER_USD`·`BUDGET_TZ`)를 M17 설정으로 옮김(`kit_ai.E301`·`kit_usage.E003` 가 알려 준다), `USAGE["MIGRATE_KRW_PER_USD"]` 를 정해 넣고 `migrate`, `*_krw` 가 필요한 화면은 `DISPLAY_KRW_PER_USD` 설정, `AiRun`·`GET /kit/ai/budget` 응답 필드 변화. |

**승인 큐·자동화**

| 규약 | 내용 |
|---|---|
| `Action` | 코드로 등록하는 실행 단위: `key`, `scope`, `preview(payload) -> 표시용`, `execute(principal, payload) -> 결과`. 예: `notify.send`, `booking.update_status`. |
| `Proposal` | `id`, `tenant`, `action_key`, `target`, `target_version`(만들 때 대상의 판 번호·`updated_at`), `payload`, `draft_text`(AI가 쓴 문장), `reason`(AI 판단 근거 3줄 이내), `ai_run`(null 가능), `rule`(null 가능 — K18에서는 항상 null, K19가 FK를 더한다), `origin`(rule·mcp·manual), `requested_by_user`(사람 요청자 `user_id`, 규칙발이면 null), `requested_via`(web·api·mcp), `requested_scopes`(요청 당시 위임 상한), `rule_owner_user`(규칙발이면 규칙 owner), `decision_kind`(human·auto), `executor_principal`(AI·system 주체 표시), `status`(pending·approved·rejected·executing·executed·failed·expired), `version`(낙관적 잠금), `decided_by_user`, `decided_at`, `decision_note`, `edited`(사람이 고쳤나), `expires_at`, `execution_key`(멱등 키 = `proposal.id`) |
| `Rule` | `name`, `trigger`(이벤트 이름 또는 주기), `condition`(필드 비교 목록, 코드 없음), `purpose`(프롬프트 키), `action_key`, `mode`(auto·approve), `scopes`(AI 주체에 줄 스코프), `enabled`, `owner`, 집계 `runs_7d`·`auto_7d`·`pending`·`failed_7d`. 만들기·켜기/끄기·mode 바꾸기는 `ai.manage` 스코프(auto 로 올리기는 웹 세션만) |
| `RuleRun` | 규칙이 한 번 걸린 기록: `rule`, `event`, `dedupe_key`, `fields`, `status`(pending·running·done·failed·skipped), `lease_until`, `attempts`, `ai_run`, `proposal`, `failure`, `depth`(규칙 연쇄 깊이). 이벤트를 쏜 트랜잭션에서 쌓이고 워커가 처리한다. `(rule, dedupe_key)` 유일 — 같은 회차·대상은 한 번. `GET /kit/ai/rules/{id}/runs` |
| 흐름 | 트리거 → 조건 → AiRun → `Proposal` → mode가 auto면 바로 execute, approve면 대기 → 사람이 승인(초안 수정 가능)/반려 → execute → 결과 기록. 실행 주체는 AI 주체, 승인자는 감사에 함께. `approval="human"` 액션은 규칙 mode가 auto여도 approve로 취급. |
| auto 경로 | 자동 실행 자격: `origin=rule` + 규칙 `mode=auto` + 액션이 `approval="human"` 아님 — 셋 다일 때만. mcp·manual 제안과 `approval="human"` 액션은 언제나 `pending`으로 가고 사람 승인 없이는 실행되지 않는다. 자격이 있으면 제안을 `status=approved`, `decision_kind=auto`, `decided_by_user=null`로 만들고 사람 승인과 같은 `approved → executing` 조건부 전이를 탄다. 실행 직전 검사에서 승인자 검사 자리는 「자동 자격 재확인」이 대신한다: 규칙이 여전히 `enabled`·`mode=auto`이고 액션이 `approval="human"`이 아닐 것(아니면 `failed: auto_revoked` — 승인으로 넘기지 않고 다시 제안). 근원(규칙 owner) 검사·객체 규칙·`target_version` 검사는 사람 승인 경로와 같다. `decision_kind`(human·auto)는 `Proposal` 필드, 감사에 승인자 대신 `auto(rule=<id>)`. |
| 실행 권한 | 승인 큐는 권한을 늘리지 못한다 — 실행은 「권한의 근원」과 승인자 **둘 다** 그 동작을 그 대상에 할 수 있을 때만. 근원(origin별): `rule` → 규칙 owner(실효 스코프 = 규칙 스코프 ∩ owner 실행 시점 스코프), `mcp`·`manual` → 요청자(실효 스코프 = 요청 당시 위임 상한(토큰 스코프 ∩ 역할, `Proposal.requested_scopes`에 저장) ∩ 요청자의 실행 시점 역할 스코프). 실행 주체 `executor_principal`(kind=ai 또는 system)의 `scopes`는 이 근원 실효 스코프로 만들고, 객체 규칙은 근원 사용자의 신원으로 판정한다(예: 담당 강사 규칙은 요청자가 담당인지). 실행 직전 `check(근원, action.scope, target)`와 `check(승인자, action.scope, target)`(auto 경로는 승인자 검사 대신 「자동 자격 재확인」)가 모두 허가여야 한다 — 하나라도 거부면 `failed: forbidden`(보안 기록). 근원 사용자가 비활성·멤버십 정지면 실행 안 함. |
| 상태 전이 | 조건부 갱신만: `UPDATE … SET status='approved', version=version+1 WHERE id=? AND status='pending' AND version=? AND expires_at > now` — 영향 행 0이면 409 `proposal_conflict`(동시 승인·승인과 반려 경합에서 하나만 이김). 실행: `approved → executing`도 조건부. 실행 직전 다시 검사: 만료, 승인자의 현재 스코프(승인 뒤 권한 회수 시 `failed: approver_revoked`), 규칙 owner의 현재 스코프, 대상의 `target_version`이 그대로인지(다르면 `failed: target_changed` — 다시 제안). `execute`는 `execution_key`를 받아 같은 키 재실행 시 앞 결과를 돌려준다(액션 구현 의무, 외부 효과는 M0 「외부 효과」). `executing`에서 죽으면 워커가 임대 만료 뒤 같은 키로 다시 부른다. 전이표·실행 임대는 M0.2 ②. |
| 「AI 초안」 표시 | AI가 쓴 텍스트를 저장하는 필드는 `AiAuthored` 메타(작성 run, 사람이 고쳤나)를 같이 남긴다 → UI 배지. 감사 타임라인 `ai_draft: true`. |
| 금지 | 자기 승인 금지: 결정자 `user_id`가 `requested_by_user` 또는 `rule_owner_user`와 같으면 거부(`self_approval`) — 세션·OAuth·MCP 어느 경로로 바꿔 와도 `user_id`로 비교. 결정은 웹 세션에서만(Bearer 토큰 결정 거부). 만료된 제안 실행 금지. 규칙 스코프가 owner보다 넓으면 저장 거부. |
| 이벤트 | `ai.run.completed`, `ai.proposal.created`, `ai.proposal.decided`, `ai.proposal.executed`, `ai.rule.toggled` |
| HTTP | `GET /kit/ai/proposals?filter[status]=pending`, `POST …/{id}/approve {draft_text?}`, `POST …/{id}/reject {note}`, `GET /kit/ai/rules`, `PATCH /kit/ai/rules/{id} {enabled, mode}`(`ai.manage`), `GET /kit/ai/rules/{id}/runs`, `GET /kit/ai/runs`, `GET /kit/ai/connections`(MCP 연결·외부 어댑터 상태와 권한 범위) |

**Django**: `kit_ai`(월 예산·단가는 `kit_usage`(M17)에 있다 — 없으면 `kit_ai.E302`). 확장 지점 — `@action`(Registry `ACTIONS`), 제공자 어댑터(Slot `ai.provider`), 조건 연산자(Registry `OPERATORS`), 대시보드 요약 용도(`summary.daily`)·분류(`classify.<자원>`)·다음 행동(`next_action.<자원>`) 기본 프롬프트.
**Spring**: `kit-ai` — Spring AI `ChatClient`를 제공자 어댑터로 감싸고 같은 표.
**시험 기준**: fake 제공자로 규칙 하나가 이벤트→제안→승인→실행→감사까지 / 판 바꾸기 뒤 새 실행만 새 판 / 한도 초과 시 호출 0, 한도 직전에서 동시 호출 10건 → 예약 합이 한도를 넘는 호출은 0(M17 카운터로 — 시험은 `django/tests/ai/`, 이전은 위 「M17 합침」의 시험) / 자기 승인 거부(같은 사람이 세션으로 요청하고 다른 클라이언트 토큰으로 결정해도 거부, 규칙 owner의 승인 거부) / 동시 승인 2건 → 하나만 성공·실행 1회, 승인과 반려 동시 → 하나만 / auto 경로 — auto 규칙 제안은 사람 결정 없이 실행 1회·감사 `auto(rule=…)`, 실행 직전 규칙을 끄거나 approve로 바꾸면 `failed: auto_revoked`·외부 효과 0 / 사람 승인 강제(따로) — auto 규칙이 `approval="human"` 액션을 내면 `pending`·실행 0, 다른 직원 승인 뒤에만 실행, mcp·manual 제안은 auto 자격 없음 / 권한 확대 시험 — `booking.read`만 위임된 MCP 토큰은 쓰기 도구가 `tools/list`에 없고 `tools/call`은 입구에서 거부(제안 0), 필요한 스코프로 위임된 토큰으로 제안을 만든 뒤 요청자 역할에서 그 스코프를 회수 → owner가 승인해도 `failed: forbidden`, 담당이 아닌 강사가 요청한 제안을 owner가 승인 → 객체 규칙 거부, 요청자 역할 회수 뒤 실행 → 거부 / 승인 뒤 승인자 역할 회수 → 실행 `failed: approver_revoked` / 대상이 바뀐 뒤 실행 → `target_changed` / `executing` 중 워커 죽임 → 재실행해도 외부 효과 1회 / 승인 때 고친 초안이 실행 payload에 반영되고 `edited=true` / 제공자 오류(요청 전 실패 — `effect=none`) 시 대체 모델로 1회, 응답을 잃은 호출(`effect=possible`) → 대체 0·`provider_uncertain`·예약액 정산(M0.2 ③).
**범위 밖**: 에이전트 루프(여러 번 도구 호출하며 스스로 계획), 임베딩·RAG, 미세 조정, 스트리밍 UI.

### M6 알림 발송

**목적**: 알림톡·SMS·메일을 템플릿·예약·재시도·대체 발송으로 보낸다.

| 규약 | 내용 |
|---|---|
| `Channel` | `send(Message) -> SendResult(provider_id, accepted)`, `status(provider_id)`, `lookup(idempotency_key)`. Slot `notify.channel`(M0.1, keyed — email·sms·lms·alimtalk, `per_tenant`): 어댑터 `smtp`(메일), `solapi`(SMS·LMS·알림톡), `fake`. 능력 {`lookup`, `tracks_delivery`}, 대체 사슬 `alimtalk` → `sms`. 다른 대행사는 고객 어댑터. |
| `Template` | `key`, `channel`(alimtalk·sms·lms·email), `subject`, `body`(변수 `#{이름}` — 알림톡 문법에 맞춤), `kakao_template_code`, `kakao_status`(승인 대기·승인·반려), `buttons`, `purpose`(info·ad), `fallback_template`(알림톡의 SMS/LMS 대체 문구, 선택) |
| `Message` | `id`, `tenant`, `recipient`(전화·메일), `channel`, `template`, `vars`, `due_at`, `status`(queued·sending·accepted·delivered·failed·cancelled·unknown), `attempts`, `provider_id`, `adapter`·`account_id`(M0.1 — 첫 발송 전에 고정), `idempotency_key`, `fallback_of`(대체 발송이면 원 메시지), `error`, `related`(대상 객체). `accepted`=대행사 접수, `delivered`=최종 전달(결과 웹훅 또는 `status` 조회) — 둘을 구분해 기록. 상태는 M0.2 ② 전이표, 전화 `recipient`는 M0.2 ⑥ `PhoneNumber`(`e164` 저장·수신 거부 대조). |
| 채널별 정책 | 알림톡: `purpose=info`만, `kakao_status=승인`인 템플릿만 발송(광고성 내용이 일부라도 있으면 발송 불가 — 카카오 심사 가이드). `purpose=ad` 알림톡 템플릿은 저장 거부. 광고성(`ad`)은 SMS·LMS·메일만: 수신 동의 확인·밤 21시~8시 차단·「(광고)」 머리말·수신 거부 방법 문구. 수신 거부 목록은 모든 채널. 같은 (템플릿·수신자·대상) 중복 발송 막기(멱등 키). |
| 대체 발송 | 책임은 **키트 한 곳**. 솔라피 알림톡은 `kakaoOptions.disableSms=true`로 대행사 자체 대체 발송을 끄고, 알림톡 실패가 최종 확인되면 키트가 `fallback_template`으로 SMS/LMS `Message`를 새로 만든다(1회, `fallback_of` 연결). 대체 문구가 없으면 대체하지 않는다. SMS·LMS 키에 바인딩된 계정마다 발신번호(계정 옵션 `SENDER` — M0.1 「발신번호」)가 없으면 설정 점검 실패. 길이는 솔라피 기준대로 **EUC-KR 바이트**(한글 2바이트, 영문·숫자·공백·줄바꿈 1바이트)로 세어 90바이트 넘으면 LMS로(키트가 정하고 대행사 자동 판별에 맡기지 않는다), LMS 2,000바이트 초과는 발송 전 거부. EUC-KR로 표현할 수 없는 문자(이모지·일부 한자·확장 한글)가 있는 SMS/LMS는 발송 전 `unencodable_char`(문자 위치 포함)로 거부 — 대행사의 처리가 문서에 없으므로 몰래 바꾸지 않는다. 알림톡 본문은 이 제한 밖(대체 문구에만 적용). |
| 예약·재시도 | 코어 Outbox(`due_at`) — 대행사 예약 발송 기능은 쓰지 않는다(키트가 시각에 보낸다). 그래서 취소·변경은 `queued` 동안 `cancel(message)`·`reschedule(message, due_at)`로 Outbox 행을 고치고, `sending` 이후에는 거부. 일시 오류만 재시도, 번호 오류는 즉시 failed. 재시도 전에 `lookup`으로 접수 여부 재조회(M0 「외부 효과」). |
| 결과 웹훅 | 신뢰 경계: 웹훅 본문은 「다시 조회하라」는 신호일 뿐, 상태·대체 발송은 대행사 조회 API(`status(provider_id)`) 결과로만 정한다(M9 PG 웹훅과 같은 원칙). ① 서명: 솔라피는 등록 때 `secret`을 넣어 `X-Solapi-Signature: t=<유닉스 초>,v1=<hex>`를 받는다 — `HMAC-SHA256(key=hex(SHA1(secret)), msg="<t>.<원본 본문 바이트>")`를 상수 시간 비교, 파싱 전 원본 바이트로 검사. 서명 없는 요청과 옛 `X-Solapi-Secret`만 온 요청은 401. ② 시각: 문서대로 `|now−t| ≤ 300초`를 넘으면 401(재전송 때 `t`가 새로 붙는지 문서에 없어 거부해도 손실 없음 — 아래 정기 조회가 상태를 맞춘다). ③ 결속: URL `/kit/notify/webhooks/solapi/<endpoint_id>/`가 테넌트·대행사 계정·비밀을 정하고, 본문의 `messageId`가 그 엔드포인트의 (테넌트, 어댑터, 계정 `ID`) 범위에서 `Message.provider_id`와 맞을 때만 재조회 대상(M0.1 「웹훅 엔드포인트」) — 모르는 id는 무시·보안 기록. ④ 중복: 본문은 배열(여러 이벤트) — (`endpoint_id`, `messageId`, 이벤트 이름) 단위로 재조회를 한 번만 예약, 상태는 앞으로만 간다(`delivered`·`failed` 뒤 되돌림 없음), 대체 발송은 `fallback_of` 유일 제약으로 1회. ⑤ 누락 복구는 jobs 없이 코어 Outbox로: `accepted`를 기록하는 같은 트랜잭션에 상태 조회 Outbox 행(`due_at`=+10분)을 넣고, 조회 결과가 최종(`delivered`·`failed`)이 아니면 다음 조회 행을 간격을 늘려(10분·30분·2시간·6시간·24시간) 다시 넣는다 — 24시간 뒤에도 미확정이면 `unknown`·운영 알림. 웹훅이 먼저 와서 최종 상태가 되면 남은 조회 행은 할 일 없이 끝난다. 그래서 notify는 jobs에 의존하지 않고 K14(K13 Outbox 위)에서 완결된다. 비밀은 `EncryptedField`(M13, 없으면 설정값) — 키트가 웹훅 등록 때 무작위 생성. 재조회 HTTP는 M0.2 ③ 관문. |
| 이벤트 | `notify.message.sent`, `notify.message.failed`, `notify.message.delivered`(대행사 결과 웹훅 → 조회로 확인) |

**Django**: `kit_notify`. `notify.send(template_key, to=..., vars=..., due_at=..., related=obj)`. 확장 지점 — 채널 어댑터(Slot `notify.channel`, 테넌트별 계정은 M0.1 「테넌트 바인딩」), 수신자 해석(`recipient_for(user)`), 결과 웹훅 URL `/kit/notify/webhooks/<provider>/`.
**Spring**: `kit-notify` — `NotificationSender` 빈 + 같은 대기열.
**시험 기준**: fake 채널로 예약 발송이 `due_at` 전에는 안 나감 / 예약 취소·시각 변경(queued) 성공, sending 이후 거부 / 알림톡 실패 → 키트가 SMS 대체 1회, 솔라피 어댑터가 만든 요청 본문에 `disableSms: true`(HTTP 가짜 서버로 본문 검사 — 응답 고정본은 솔라피 공식 문서 예시로 만들고 실계정 녹화는 L02에서 교체) / `purpose=ad` 알림톡 템플릿 저장 거부 / 광고성 밤 발송 차단 / 길이 벡터 `spec/vectors/notify/sms-length.json`: 한글 45자(90B) → SMS, 한글 46자(92B) → LMS, 영문 90자 → SMS·91자 → LMS, 한글 44자+영문 2자(90B) → SMS, 이모지 1개 포함 → `unencodable_char`, 2,001바이트 → 거부 / 발신번호 미등록 시 `kit_check` 실패 / 접수(accepted)와 전달(delivered)이 따로 기록 / 멱등 키 중복 0 / 템플릿 변수 누락 시 발송 전 오류 / 결과 웹훅 벡터 `spec/vectors/notify/solapi-webhook.json`(문서 예시 본문·비밀·`t`로 만든 서명): 맞는 서명 → 재조회 예약, 본문 1바이트 바꿈·서명 없음·`X-Solapi-Secret`만·301초 지난 `t` → 401, **위조한 알림톡 실패 통보(서명 틀림, 또는 서명은 맞지만 조회 결과가 delivered) → 대체 SMS 0건**, 다른 테넌트의 `messageId` → 무시·보안 기록·발송 0, 같은 실패 통보 2번(재전송) → 대체 1건 / 웹훅이 오지 않음 → FixedClock으로 시각을 넘기면 Outbox 상태 조회로 `delivered`(jobs 모듈 미설치 상태에서), 24시간 미확정 → `unknown`·운영 알림.
**범위 밖**: 앱 푸시(FCM), 친구톡, 대량 마케팅 캠페인 관리, 수신 통계 대시보드.

### M7 엑셀 가져오기·내보내기

**목적**: 열 정의 하나로 내보내기와 「올리기 → 미리보기 → 줄 단위 오류 → 확정」 가져오기를 한다.

| 규약 | 내용 |
|---|---|
| `SheetSpec` | `columns[]`: `header`(한글 제목), `field`, `type`(text·int·decimal·date·datetime·bool·choice·phone·email·money), `required`, `choices`(표시값↔저장값), `parse`/`format` 훅, `example`. `key_fields`(갱신 기준), `mode`(create·upsert). `phone` 칸은 M0.2 ⑥ `PhoneNumber.parse`(여러 번호 거부). |
| 내보내기 | 목록 규약(M0)의 쿼리 그대로 → xlsx 스트리밍(또는 CSV UTF-8 BOM/CP949). 첫 줄 제목, 형식 지정 셀(날짜·금액). 10만 줄 넘으면 jobs 작업으로 돌려 storage 서명 주소(jobs·storage 둘 중 하나라도 없으면 501 `feature_unavailable` — storage(M11) 전까지는 늘 501). 출력 필드는 M0 「필드 공개」, privacy가 있으면 마스킹 추가. |
| 수식 방지 | 사용자 값 문자열은 xlsx에 항상 문자열 셀(`data_type='s'`)로 쓰고 수식 셀을 만들지 않는다. CSV는 `=`·`+`·`-`·`@`·탭·CR로 시작하는 값 앞에 `'`를 붙인다(숫자형 열의 음수는 숫자로 쓰므로 해당 없음). 오류 파일도 같은 규칙. 가져오기 때 수식 셀은 계산하지 않고 `invalid_type`. |
| 자원 제한 | 올리기 파일 10MB, xlsx 압축 해제 합계 100MB·항목 수 1만(zip 폭탄), 시트 1개, 행 5만·열 100(spec별 덮어쓰기). 넘으면 파싱 전에 거부(`file_too_large`·`too_many_rows`). 파싱은 openpyxl `read_only=True`. |
| 양식 | `GET …/template.xlsx` — 제목 줄 + 예시 줄 + 선택지 드롭다운(데이터 유효성). |
| `ImportJob` | `id`, `tenant`, `spec_key`, `file`, `status`(uploaded·validated·committing·committed·failed·expired — `committing`은 확정 트랜잭션 진행 중, 임대 만료 시 `validated`로 되돌림), `total`, `valid`, `invalid`, `errors[]`, `created_by`, `committed_at` 전이표·확정 임대는 M0.2 ②. |
| 오류 | 줄마다 `{row, column, code, message, value}`. 코드: `required`, `invalid_type`, `invalid_choice`, `duplicate_in_file`, `not_found`(참조), `exists`(create 모드), `forbidden`(객체 권한). |
| 확정 | `all_or_nothing`(기본) 또는 `valid_only`. 한 트랜잭션 안에서 **전부 다시 검증**한다(미리보기 뒤 바뀐 데이터·권한·참조 반영 — 미리보기와 결과가 다르면 `valid`/`invalid` 수를 다시 내고 all_or_nothing이면 확정 거부 `revalidation_failed`). 확정 시 `ImportJob` 행을 `FOR UPDATE`로 잠가 같은 작업 동시 확정을 막고(`uploaded/validated → committing` 조건부 전이), upsert는 `(tenant, key_fields)` 유일 제약 + `select_for_update`로 동시 가져오기 경합 시 한쪽이 `exists`/재시도. 줄 저장은 `SheetSpec.save_row` = 업무 서비스 함수(기본 제공 없음 — 모델 직접 저장 기본값을 두지 않는다). 줄마다 감사(`via=import`, `meta.import_job`). 같은 (테넌트, 파일 해시) 재확정 금지(유일 제약). |
| 오류 파일 | 원본에 「오류」 열을 더한 xlsx 내려받기 — 고쳐서 다시 올린다. 올린 사람과 `sheets.import` 스코프 보유자만. 원본·오류 파일은 DB(`BinaryField`)에 보관하고, 내려받기는 서명 주소 대신 요청마다 권한을 확인한 뒤 응답 본문으로 직접 준다. 7일 뒤 삭제(설정). |
| 이벤트 | `sheets.import.committed` |

**Django**: `kit_sheets`. 확장 지점 — `SheetSpec` 등록(Registry `SHEETS`, M0.1), 열 타입 추가, 줄 저장 함수(`save_row`, 필수 — 업무 서비스 함수).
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
| `Gateway` | `prepare(order) -> CheckoutParams`(키트가 만든 `payment_id`·금액·상점 식별자), `complete(payment, client_result) -> PaymentResult` = **결제 결과 확인**(어댑터마다 다름: 토스는 `paymentKey`로 승인 API 호출, 포트원 V2는 `GET /payments/{paymentId}` 조회 후 금액·상태 검증), `confirm_manual(payment, payment_token)`(포트원 수동 승인 채널만 — 능력 `manual_confirm`), `cancel(payment, amount, reason, idempotency_key)`, `verify_webhook(request) -> Event`, `fetch(payment)`(재조회). Slot `payments.gateway`(M0.1, keyed — 키는 PG 이름, `per_tenant` — 테넌트마다 상점): 어댑터 `toss`, `portone`(V2), `fake`. 능력 {`manual_confirm`, `partial_cancel`, `virtual_account`}(위 `caps`가 이것). `Payment.gateway`·`store_id`가 결제 때의 (어댑터, 계정)이고 재조회·취소·웹훅은 그 계정으로(M0.1 「외부 효과와 계정」). |
| 결제수단 | 첫 판 지원: 카드·간편결제(토스페이·카카오페이·네이버페이 — PG가 주는 범위). 가상계좌는 `waiting_deposit` 상태로 받되 첫 판 데모 범위 밖. 그 밖은 범위 밖. |
| `Payment` | `id`(= PG에 넘기는 `payment_id`/`orderId`), `tenant`, `order_ref`, `amount`, `currency=KRW`, `status`(ready·pending·waiting_deposit·paid·partial_cancelled·cancelled·failed·expired·unknown), `gateway`(Slot 키), `adapter`·`account_id`(M0.1 계정 — `prepare`에서 고정, 뒤의 모든 PG 호출이 이것으로), `store_id`(PG가 주는 상점·채널 식별자 — 결속 검사에 쓰는 자료이고 계정 `ID`와 별개), `pg_tid`, `method`, `paid_at`, `receipt_url`, `raw`(마스킹), `last_event_at`(PG 이벤트 시각), `version`. 상태는 M0.2 ② 전이표로 선언하고, PG 호출은 M0.2 ③ 관문. |
| `Refund` | `payment`, `amount`, `reason`, `status`(reserved·requested·completed·failed·unknown), `requested_by_user`, `idempotency_key`, `pg_cancel_id` |
| 안전 | 금액은 서버 주문에서 다시 계산해 비교(클라이언트 금액 불신). PG 응답·웹훅의 (상점·`payment_id`·주문·금액·통화·PG 거래)가 키트 `Payment`와 모두 맞아야 반영(하나라도 다르면 `mismatch`로 두고 운영 알림). 승인·환불 멱등 키. 웹훅은 서명 확인 + 내용을 믿지 않고 `fetch` 재조회 결과만 반영. 웹훅은 중복·역순 수신을 전제로 하고, 상태는 재조회 결과로만 정하므로 순서가 무관하다. 중복 처리는 웹훅에 안정 id가 있느냐로 갈린다: 안정 이벤트 id가 있으면(토스 `eventId` — 재전송에도 같은 값) 그 id로 중복을 버린다. 없으면(토스 `PAYMENT_STATUS_CHANGED`는 본문에 `eventId`가 없고, `tosspayments-webhook-transmission-id`는 보낼 때마다 새로 발급돼 중복 처리에 쓰면 안 된다 — 토스 웹훅 문서) 버리지 않고 **매번 재조회**하되 반영을 멱등으로 만든다: 재조회 결과가 저장된 상태·금액·취소 합과 같으면 판 번호를 올리지 않고 이벤트(`payments.payment.*`)도 다시 내지 않는다(변화 없음 = 아무 일 없음), 다르면 아래 판 번호 조건부 저장. 상태 변화 이벤트는 (payment, 새 상태, 새 `version`) 유일로 한 번만 나간다. `last_event_at`은 순서 판단에 쓰지 않는다(재조회 생략 근거로도 쓰지 않음). 결과 미확정(타임아웃·5xx): `unknown`으로 두고 재조회. **상태 저장은 판 번호 조건부 하나로**: 웹훅·결제 결과 확인 응답·수동 승인 응답·환불 응답·정기 재조회 — 다섯 경로 모두 PG 호출 **전에** 읽은 `Payment.version`을 들고 `UPDATE … SET status=?, …, version=version+1 WHERE id=? AND version=?`로만 쓴다. 영향 행 0이면(그 사이 다른 경로가 저장) 저장하지 않고 `fetch`로 다시 조회해 새 판으로 재시도(최대 3회, 넘으면 `unknown` 유지·재조회 작업). PG 응답을 받은 뒤 잠금 없이 덮어쓰는 경로는 없다. `Refund` 상태도 같은 방식(`Refund.version`). 정기 재조회: `pending`·`unknown`·`waiting_deposit`을 jobs가 10분마다 `fetch`(24시간 지나면 운영 알림). |
| 환불 | 환불 가능액 **예약**: `Payment` 행 `FOR UPDATE` → `결제액 − (completed + reserved + requested + unknown 환불 합)` ≥ 요청액이어야 `Refund(reserved)` 생성 → 커밋 → PG 호출(멱등 키) → 결과로 completed/failed(failed면 예약 해제). 응답 유실 시 `unknown` 유지·재조회로 확정(해제하지 않는다). 같은 `idempotency_key` 재요청은 앞 결과. 환불은 M3 `approval="human"` 도구. |
| 일할 계산 | 순수 함수 `prorate(amount, period_start, period_end, effective_at, basis=days·used_sessions, used=None, total=None, rounding=<필수 인자>)` → `{used, refundable}`. 키트는 계산 기본 연산만 — 반올림 단위·위약금·학원법 환불 기준 같은 업종 정책은 고객(데모는 `example/policies.py`)이 정한다. 벡터로 고정. |
| 정산 | `SettlementPeriod`(기간·상태 open·closing·closed), `SettlementLine`(정산 대상·매출·환불·수수료·지급액). 수수료 계산은 확장 지점 `fee_rule(line)`(기본 0). 마감은 M12 작업(jobs 필수), 마감 뒤 수정은 조정 줄로만. 정산서는 M10. |
| 이벤트 | `payments.payment.paid`, `payments.payment.cancelled`, `payments.refund.completed`, `payments.settlement.closed` |

**Django**: `kit_payments`. 확장 지점 — PG 어댑터(Slot `payments.gateway`), 주문 해석(`resolve_order(order_ref) -> amount, name`), 수수료 규칙, 환불 정책, 정산 대상 분류.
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

**Django**: `kit_documents`. 확장 지점 — 템플릿, 번호 형식, 서명 페이지 문구. PDF 렌더러는 Slot이 아니다(M0.1 「Slot이 아닌 것」), 파일·발송은 storage·notify Slot을 거친다.
**Spring**: `kit-documents` — openhtmltopdf + 같은 표.
**시험 기준**: 같은 데이터·판이면 같은 내용 — 판정: `pdftotext` 추출 텍스트가 기준 텍스트(`spec/vectors/documents/*.txt`)와 정확히 같고, `pdffonts` 결과 모든 글꼴이 `emb=yes`이며 Pretendard/Noto Sans KR 부분집합만, 쪽 수 같음(PDF 바이트 해시는 생성 시각 때문에 비교하지 않는다) / 템플릿에 `<img src="file:///etc/passwd">`·`http://169.254.169.254/` → 렌더링 결과에 그 내용 없음·요청 0 / 무한 루프 CSS(거대 표) → 30초에 `render_failed` / 연번 동시 발행 중복 0 / 코드 5회 틀리면 잠김 / 재발행 뒤 옛 서명 요청 거부 / 서명 뒤 원본 해시 바뀌면 `verify` 실패 / 만료 링크 거부 / 완료본 교부 기록.
**범위 밖**(D2): 공동인증서 등 인증서 기반 전자서명, 외부 전자계약 서비스 연동, 문서 편집기.

### M11 파일 저장소

**목적**: 로컬·S3 호환 저장소를 한 인터페이스로 쓰고, 권한 확인 뒤 서명된 주소로 주고받는다.

| 규약 | 내용 |
|---|---|
| `StorageBackend` | `put(key, stream, content_type)`, `open(key)`, `delete(key)`, `signed_url(key, method=GET·PUT, expires=300, filename=None)`. Slot `storage.backend`(M0.1, single, `per_tenant` 아님 — 테넌트는 키 접두어로 갈린다): 어댑터 `local`(HMAC 서명 + Django 뷰), `s3`(AWS·NCP Object Storage·R2·MinIO — `[s3]` extras는 어댑터 모듈 안에서만 import), `fake`. |
| `StoredFile` | `id`, `tenant`, `key`(`<tenant>/<purpose>/<ULID>`), `name`, `size`, `content_type`, `sha256`, `owner`, `purpose`, `related`, `retain_until`, `status`(pending·ready·deleted) |
| 올리기 | 서명된 PUT은 **임시 키** `<tenant>/_incoming/<ULID>`에만(300초, `Content-Length` 상한·`Content-Type` 서명에 포함) → `complete` 호출 → 서버가 임시 객체를 **한 번 읽으며** 크기·해시·형식을 계산하는 동시에 같은 바이트를 **불변 키** `<tenant>/<purpose>/<ULID>`로 올린다(스트리밍 멀티파트 업로드) → 해시·크기가 맞으면 ready, 틀리면 불변 키 객체 삭제. 검증한 바이트와 불변 키 바이트가 같은 스트림이라 검증과 복사 사이에 임시 객체를 덮어써도 소용없다(버킷 버전 관리·S3 호환 저장소의 조건부 복사 지원 여부에 기대지 않는다). 최적화로 서버 쪽 `CopyObject`를 쓸 때는 버전 관리가 켜진 버킷에서 검증한 `VersionId`를 `x-amz-copy-source`에 고정하거나 `x-amz-copy-source-if-match`(검증 때 ETag)를 걸고, 복사본을 다시 읽어 해시를 재확인한 뒤에만 ready — 이 길은 설정 `STORAGE_SERVER_COPY=True`일 때만. 임시 객체 삭제. 불변 키에는 PUT 서명 주소를 내지 않으므로 ready 뒤 덮어쓸 수 없다. 처리 안 된 임시 객체는 하루 뒤 정리(버킷 수명 주기 규칙). 허용 형식·최대 크기는 purpose별. |
| 권한 | 서명 주소 발급 전 perm `check`. 주소에 테넌트 접두어 강제. |
| 이벤트 | `storage.file.ready`, `storage.file.deleted` |

**Django**: `kit_storage`. Django `Storage` API와 별개(미디어 필드는 `KitFileField`가 `StoredFile`을 가리킨다). 확장 지점 — 저장소 어댑터(Slot `storage.backend`), purpose 정책.
**Spring**: `kit-storage` — AWS SDK v2 S3 Presigner.
**시험 기준**: MinIO 컨테이너로 서명 PUT·GET / 만료 주소 거부 / 다른 테넌트 키 서명 거부 / 크기·해시 불일치 시 ready 안 됨 / `complete` 뒤 살아 있는 PUT 주소로 다시 올려도 ready 파일의 바이트·해시 그대로(임시 키에만 써짐) / 경합 시험: fake 저장소가 `complete`의 읽기 도중(첫 청크 뒤) 임시 객체를 다른 바이트로 바꿔도 불변 키 바이트의 해시 = 기록된 `sha256` / `STORAGE_SERVER_COPY=True`에서 검증 뒤 덮어쓰기 → 조건부 복사 실패 또는 재확인 불일치로 ready 안 됨 / 불변 키로 PUT 서명 요청 거부.
**범위 밖**: 바이러스 검사, 이미지 변환·썸네일, CDN.

### M12 예약 작업

**목적**: 정산 마감·리마인더 같은 주기 작업을 DB 잠금으로 한 번만 돌리고 기록한다.

| 규약 | 내용 |
|---|---|
| 선언 | `periodic(key, cron="0 2 * * *", tz="Asia/Seoul", missed="run_once"·"skip", timeout=600, scope="tenant"·"global")`. 기본 `tenant`: 테넌트마다 따로 돈다. `global`은 테넌트 문맥 없이 한 번(예: 감시·키 재암호화). `single` 테넌시에서는 기본 테넌트 하나. |
| `JobRun` | `key`, `tenant`(global이면 null), `run_slot`(NULL 없는 실행 구분 키: 하위 실행은 `t:<tenant_id>`, 부모·global은 `*` — 문자열, NOT NULL), `parent`(테넌트 하위 실행이면 부모 회차), `scheduled_for`, `started_at`, `finished_at`, `status`(pending·running·ok·failed·timeout·skipped — `pending`은 회차 행을 만들고 임대 전), `error`, `output`(요약) 상태·임대는 M0.2 ②, 본문 오류 분류는 M0.2 ①. |
| 실행 | 코어 워커가 돈다. `scope=tenant` 작업은 회차마다 부모 `JobRun(tenant=null)` 하나가 그 시점 `active` 테넌트마다 하위 `JobRun`을 만들고, 하위 실행은 `with_tenant`로 돈다(한 테넌트 실패가 다른 테넌트를 막지 않음, 부모 상태는 하위 집계). 유일 제약: 조건 없는 일반 유일 제약 하나 `(key, run_slot, scheduled_for)` — `run_slot`에 NULL이 없으므로 부모·global·하위 모두 같은 제약으로 막힌다. 부분(조건부) 유일 인덱스는 쓰지 않는다 — Django `UniqueConstraint.condition`은 MySQL·MariaDB에서 지원되지 않아 무시되므로 3절 지원 DB 전부에서 성립하지 않는다. 행 생성은 `INSERT`(유일 위반이면 이미 다른 워커가 만든 것으로 보고 넘어감). 실행은 임대(`locked_until`, timeout + 여유)로 집는다 — 임대가 끝난 `running`은 죽은 것으로 보고 다시 집는다. 그래서 작업 본문은 다시 돌아도 같은 결과여야 한다(멱등 의무, 외부 효과는 M0 「외부 효과」 — 멱등 키 `job:<key>:<tenant>:<scheduled_for>`). 실패 재시도 횟수 설정. |
| 일회성 | `schedule_at(func_path, at, args)` — 리마인더(예약 하루 전 알림). Outbox 위에 얹는다(같은 트랜잭션에 행을 쓴다). |
| 운영 | `manage.py kit_jobs list|run <key>|history`. 실패는 notify로 운영자에게(M14). |
| 이벤트 | `jobs.run.failed` |

**Django**: `kit_jobs`. 확장 지점 — 작업 등록(Registry `JOBS`, M0.1).
**Spring**: `kit-jobs` — ShedLock 방식 잠금 + 같은 `JobRun` 표.
**시험 기준**: FixedClock으로 놓친 실행 정책 / 워커 둘에 실행 1회 / 테넌트 셋 × 같은 작업 → 하위 실행 3건(충돌 없음), B 실패해도 A·C ok, 같은 회차 부모·global·하위를 워커 둘이 동시에 만들기(장벽으로 맞춰 실제 DB에서 경합) → 각 1행만(PostgreSQL·MySQL 8.4 CI 서비스 컨테이너 각각 — SQLite 대체 금지) / 실행 중 워커 죽임 → 임대 만료 뒤 재실행, 외부 효과(fake 발송) 1회 / timeout 기록 / 일회성 작업 취소.
**범위 밖**: 작업 흐름(DAG), 분산 큐, 화면에서 cron 편집.

### M13 개인정보 보호

**목적**: 마스킹·필드 암호화·보관 기간 파기·열람 기록을 모델 선언으로 건다.

| 규약 | 내용 |
|---|---|
| 개인정보 표시 | 필드에 `pii=name·phone·email·address·birth·account·rrn·text` 표시. 표시된 필드는 API·엑셀·감사·로그·AI 입력에서 기본 마스킹. 이 층은 M0 「필드 공개」(허용 목록·`read_scope`·`secret`) 위에 얹힌다 — privacy를 꺼도 필드 공개 규칙은 그대로 돈다. |
| 마스킹 | `홍*동`, `010-****-1234`, `ho***@example.com`, 주소 동까지, 계좌 뒤 4자리. 벡터로 고정. 전화는 M0.2 ⑥ `PhoneNumber.masked()`. |
| 해제 | `privacy.reveal` 스코프가 있어야 원문. 원문 열람마다 감사(`privacy.revealed`). |
| 접속기록 | 개인정보처리시스템 접속기록 `AccessLog`(감사와 별도 표, 추가만): 계정(`user_id`·`actor_display`), 접속 일시, 접속지(IP), 처리한 정보주체 식별 정보(대상 `target_type/id` — 개인정보 원문은 넣지 않는다), 수행 업무(조회·원문 열람·수정·삭제·**다운로드**·가져오기·내보내기). 다운로드·내보내기는 건수와 사유(입력 필수 — 설정으로 끌 수 있음)를 남긴다. 보관: 기본 1년, 설정 `ACCESS_LOG_RETENTION="2y"` — 5만 명 이상 처리, 고유식별정보·민감정보 처리 시스템은 2년 이상(안전성 확보조치 기준 제8조①). 점검: `kit_privacy access-review` 보고서(대량 다운로드·업무 시간 밖 조회 표시) — 점검 주기는 고객 내부관리계획에서 정한다(2025-10 개정으로 「월 1회」가 내부관리계획 사항이 됨, 납품 전 고시 원문 재확인). 위변조 방지: 행 해시 사슬(M4 `HASH_CHAIN`) 필수 + 백업 별도 보관, 기록 수정·삭제 API 없음. |
| 암호화 | `EncryptedField`(AES-256-GCM, 값 앞에 키 id). 키 묶음은 환경 변수(또는 고객 KMS 확장 지점), 회전 명령 `kit_privacy rotate`: 새 키로 쓰기 → 옛 값 일괄 재암호화(작업, 진행률 기록) → 옛 키로 된 값 0 확인 뒤 `kit_privacy retire <kid>`로 **운영 키 묶음에서 제거**(남아 있으면 거부). 제거한 키는 바로 없애지 않고 복구용 키 보관소(`KIT_RECOVERY_KEYS` — 운영 환경 변수 밖, 고객이 오프라인·별도 비밀 저장소에 두는 묶음, 위치는 인수 문서)로 옮긴다. 그 키로 된 암호문이 들어 있을 수 있는 마지막 백업이 보관 주기(최대 6개월, M14)로 사라진 뒤에만 `kit_privacy destroy <kid>`가 허용된다(`retired_at + 백업 최대 보관 기간` 이전이면 거부). 백업은 재암호화하지 않는다(백업은 불변으로 둔다). 복원 절차는 복구 키를 일시 적재 → 복원 → `kit_privacy rotate`로 현재 키 재암호화 → 복구 키 내림. 정확히 일치 검색은 HMAC 블라인드 인덱스 필드 — 인덱스 키는 암호화 키와 별개, 바꾸면 인덱스 전체 재계산(`kit_privacy reindex`). 키는 로그·오류·`kit_check` 출력에 나오지 않는다. |
| 보관 정책 | `RetentionPolicy(model, basis_field, period, action=delete·anonymize·archive, filter, legal_hold)`. M12 매일 작업(jobs 필수 — 없으면 정책 등록 시 오류). `PurgeLog`(정책·건수·시각). 적용 범위: 원본 행만이 아니라 그 정보주체에 딸린 키트 데이터 — `AiRun` 입력·출력, `Proposal.payload/draft_text`, `Message.vars`·본문, `ImportJob` 원본·오류 파일, `StoredFile`(관련 객체), `Document.data`(법정 보관 대상이 아니면) — 를 `subject_links(obj)` 확장 지점으로 모아 같이 파기. 법정 보관 대상(전자상거래 계약·결제 기록 5년 등, 정책 기본값 표)은 `legal_hold`로 파기 대상에서 분리해 기간 끝까지 접근을 `privacy.reveal`로 제한하고, 기간이 끝나면 파기. 백업: 백업 안의 파기 대상은 백업 보관 주기(최대 6개월, M14)가 지나면 사라진다. 그 사이 복원에 대비해 **파기 원장** `PurgeLedger`를 DB 밖, 복원 대상과 독립된 곳에 추가 전용으로 쓴다 — 기본은 고객 지정 저장소의 별도 접두어 `_purge-ledger/<날짜>.jsonl`(백업 경로·운영 DB와 분리, 객체 잠금이 되는 저장소면 켬). 줄마다 `{tenant, model, pk, policy, action, purged_at, files:[키]}`(개인정보 원문 없음 — 내부 기본 키만), 파기 트랜잭션 커밋 전에 원장 쓰기를 먼저 하고(원장 쓰기 실패 시 파기 중단), DB의 `PurgeLog`는 요약용. 복원 흐름: 복원 직후 앱은 `PURGE_REPLAY_PENDING` 표시로 기동해 `/readyz` 503·`kit_check` 실패 → `kit_privacy reapply-purges --ledger <위치> --since <백업 시각>`이 원장의 대상을 다시 파기(이미 없는 행은 건너뜀)·파일 삭제 → 표시 해제 → 그때서야 서비스 재개. `ops/restore-check.sh`가 이 단계를 강제한다. |
| 복호 실패 표지 | `EncryptedField(on_failure="raise"\|"unreadable")` — 기본 `raise`(지금 동작 그대로: 풀 수 없으면 `DecryptionFailed`, 웹훅 비밀처럼 닫혀야 하는 열은 이대로). `unreadable`이면 풀 수 없는 값(키 없음·태그·AAD 불일치)을 읽을 때 오류 대신 `Unreadable` 값 객체를 돌려준다: 거짓 값, `repr`에는 키 id만, **원본 암호문을 안에 들고 있어** 같은 행을 다시 저장해도 암호문이 그대로 다시 쓰인다(`get_prep_value`가 원본을 돌려준다 — 새 값을 대입하면 정상 봉인). **내부 직렬화도 같다**: `value_to_string`(`dumpdata`·`serializers`)은 `Unreadable` 이면 원본 암호문을 그대로 쓰고 표지 `[unreadable]` 을 쓰지 않으며, `to_python`(`loaddata`·폼·`full_clean`)은 `enc1:` 봉투를 풀 수 없을 때 오류를 올리지 않고 원본 암호문을 든 `Unreadable` 을 돌려준다 — 표지는 출력 어댑터(목록·API·엑셀)에서만 나오고 직렬화 계약에는 나오지 않는다(키 없는 상태의 `dumpdata`→`loaddata` 가 암호문을 잃지 않는다). 목록·API·엑셀은 값 자리에 표지 `[unreadable]`만 내고 원문·암호문을 내지 않는다. `BlindIndexField` 짝은 원본이 `Unreadable`이면 다시 계산하지 않고 저장값을 둔다. `kit_privacy rotate`는 그 값을 건너뛰고 건수를 보고한다(복구 키를 적재한 뒤 다시 돌린다). `reveal`·마스킹은 표지를 원문처럼 다루지 않는다(`reveal`은 `NeedsHuman`). 운영 로그에는 요청당 한 번, 키 id와 행 id만. 코드는 지금 자리(`core/encfields.py`·`core/crypto.py`) 그대로이고 규약만 M13에 둔다. *(대장 추정 — 올리는 근거는 M16 「복호 실패를 견디는 봉인 필드」)* |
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
| 설정 점검 | `manage.py kit_check` — DEBUG·SECRET·서명 키·암호화 키·TLS·백업 설정 확인 + M0.1 시작 검사(system check, `SlotBinding` 검사, `kit_check`는 구성만 보고 `health`는 부르지 않는다 — `--health`로 따로), 실패 시 0 아닌 종료. `--demo`는 M0.1 `DEMO_MODE` 검사를 더한다 |
| 백업 | `ops/backup.sh`: pg_dump + 파일 저장소 → 고객 지정 S3/외장 경로, 일 7·주 4·월 6 보관, 복원 시험 스크립트 `restore-check.sh`(복구 키 적재 → 복원 → `reapply-purges` → 재암호화 → 기동 순서 강제). 파기 원장 `_purge-ledger/`와 복구용 키는 백업 경로와 다른 곳에 둔다. |
| 상태 감시 | `/healthz`·`/readyz`. 감시는 워커 밖의 별도 프로세스: compose의 `watchdog` 서비스(같은 이미지, `manage.py kit_watchdog` 5분 주기 루프 — 워커와 다른 컨테이너, `restart: always`) 또는 compose 없는 서버면 systemd 타이머 `kit-watchdog.timer`. 확인: 워커 박동(`WorkerHeartbeat` 90초 이내)·디스크·백업 나이·Outbox dead·작업 실패·`unknown` 결제/메시지. 알림은 Outbox를 거치지 않고 감시 프로세스가 직접 보낸다(워커가 죽어 있어도 나가도록 — `notify.channel`을 M0.1 공통 해석 경계로 해석해 Outbox 없이 바로 호출 — `DEMO_MODE`·fake 정책은 그대로 지난다 + 선택 SMS. 바인딩된 어댑터 `health`도 M0.1 「health」 규칙으로 부르고 같은 계정 연속 두 번 `down`이면 알림). 같은 문제는 1시간에 1번만 다시 알림. |
| 인수 문서 | `ops/HANDOVER.md` 틀: 접속·계정·백업 위치·복원 순서·외부 계정 목록·연락처 |

**Spring**: `ops/spring/` — 같은 compose, Actuator 상태.
**시험 기준**: 데모를 compose로 빈 VM에 올려 `kit_check` 통과 / 백업 → 새 DB 복원 → 데모 E2E 통과 / `docker compose stop worker` 뒤 **10분 이내**(박동 90초 + 감시 주기 5분 + 여유) 운영자 메일(시험용 SMTP 포획기 MailHog로 확인) 1통, 30분 동안 같은 알림 추가 0 / 감시 컨테이너를 끄면 `/readyz`는 그대로(감시는 상태 판정에 끼지 않음).
**범위 밖**: 쿠버네티스, 다중 서버 고가용성, 관제 SaaS 연동.

### M15 상품·옵션·주문

**목적**: 상품·옵션(조합 = SKU)·재고·장바구니·주문의 원장을 키트가 갖고, 결제는 M9에 맡긴다. 외부 판매 채널은 Slot/Adapter(M0.1)로 동기화한다. 1판(D9)은 여기까지이고, 첫 적용 앱은 키트 데모(`django/example`)뿐이다. 아래에서 「조율자 추정」 표시가 없는 것은 대표 결정이다.

| 규약 | 내용 |
|---|---|
| 정본 | 상품·재고·주문의 정본은 키트 DB다. 판매 채널은 키트에서 채널로 밀어 넣는 쪽(`push_*`)만 1판에 있다 — 채널에서 주문을 끌어오는 길은 없다. |
| 모델 | 모두 `TenantScoped`. `Product`(이름·설명·상태 `active`·`archived`·`cost`는 `read_scope`), `OptionAxis`(상품당 최대 3), `OptionValue`, `Sku`(축 값 조합 하나·`price`·`stock`·`stock_revision`(재고가 바뀔 때마다 같은 UPDATE 에서 +1)·`active`, 옵션 없는 상품은 SKU 하나 — 조합 유일 제약), `Cart`·`CartLine`, `Order`(`buyer_id` — 주문한 주체, 내 주문·결제 권한 판정에 쓴다·`payment_id` — 결속된 M9 결제, 결속되면 바꾸지 않는다)·`OrderLine`(주문·SKU 유일), `StockMovement`(주문·SKU·원인 유일), `ChannelSync`. 교차 테넌트 FK 금지·`tools/check_tenancy.py` 통과. 부분 유일 인덱스는 MySQL에 없으므로 일반 유일 제약만 쓴다. *(옵션 축 최대 3·SKU = 조합·옵션 없는 상품은 SKU 하나: 조율자 추정)* |
| 금액·통화 | 통화 최소 단위 정수(원). `currency` 칸을 두되 1판은 `KRW` 하나만 받는다(다른 값은 `Rejected`). 서버가 계산하고 클라이언트 금액은 보지 않는다. `Order`는 `subtotal`(라인 합)·`adjustment_total`(1판은 항상 0)·`total`(= 둘의 합)을 갖는다. *(조율자 추정)* |
| 주문 라인 | 생성 때 상품명·옵션명·단가·수량을 `OrderLine`에 **스냅숏**으로 저장한다. 뒤에 상품·가격이 바뀌어도 주문은 그대로다. *(조율자 추정)* |
| 주문 생성 입력 | `create_order`는 수량이 양의 정수가 아니면(0·음수·정수 아님·`bool`) `Rejected`다 — `stock - q`가 재고를 늘리지 못하게 하는 첫 관문. 같은 SKU 줄이 여럿이면 **한 줄로 합산**한다(수량을 더해 재고 확인·`OrderLine`·차감에 합산 수량을 쓴다). 합산을 고른 까닭: 거부보다 호출자 부담이 작고 `OrderLine(주문, SKU)`·`StockMovement(주문, SKU, 원인)` 유일 제약과 부딪치지 않는다(「열린 질문」). 장바구니는 `CartLine`이 SKU 유일이라 영향이 없다. *(조율자 추정)* |
| 주문 상태 | M0.2 ② 전이표. 상태 여섯: `pending_payment`(결제 대기)·`paid`·`fulfilled`(이행 완료)·`cancelled`·`refund_required`(환불 필요)·`refunded`(환불됨). `kinds`: OPEN = `pending_payment`·`paid`·`refund_required`·`cancelled`, DONE = `fulfilled`·`refunded`. `cancelled`가 OPEN인 까닭: 취소 뒤 늦게 성공한 결제(`late_pay`)가 이 상태에서 나가고, M0.2 ②는 끝(DONE) 상태에서 나가는 간선을 `manual=True`로만 허용하기 때문이다(「열린 질문」). 간선 여섯: `pay` `pending_payment → paid`(`where payment_id IS NULL`, 결제 결속) / `oversold` `pending_payment → refund_required`(결제 결속) / `late_pay` `cancelled → refund_required`(결제 결속, 재고 차감 없음) / `cancel` `pending_payment → cancelled` / `fulfill` `paid → fulfilled` / `refund` `{paid, refund_required} → refunded`. 끝 상태(`fulfilled`·`refunded`)에서 나가는 간선은 두지 않는다. 결제 결속은 그 전이와 같은 트랜잭션·같은 주문 행 잠금 안에서 쓴다. **[조율자 결정]** `paid` 뒤의 되돌림은 환불뿐이다 — 1판에 자동 만료·`paid` 취소는 없다. 키트는 환불을 스스로 시작하지 않으므로(「환불 모델」) `refund_required`는 운영자가 환불해야 하는 상태이고, 환불 완료와 주문 전이(`refund`)는 한 묶음이다(아래 「환불 완료 구독자」). `fulfill`은 `paid`에서만 나가고, 그 결속 결제에 끝나지 않은 환불(예약·요청 중·`unknown`)이나 완료된 환불이 있으면 같은 주문 행 잠금 안에서 거부한다(「환불 정책」). 환불이 `failed`가 돼도 주문 상태는 바뀌지 않는다. 이벤트·감사는 전이를 부른 서비스 함수가 낸다. 오류는 `IllegalTransition(Conflict)`. 전이표는 `spec/vectors/commerce/transitions.json`. *(상태 이름과 간선은 조율자 추정 — 대표 초안 「결제 대기 → 결제 완료 → 이행 완료, 취소·환불 필요·환불됨」을 M0.2 꼴로 확정, `late_pay` 간선은 리뷰 1판 반영, `refunding`·`refund_start`·`refund_fail_*` 간선은 리뷰 2판에서 범위 밖으로 뺌)* |
| 재고 차감 시점 | **결제 확정**(M9 `payments.payment.paid`) 때 한 번이다. 장바구니에 담기·주문 생성은 재고를 예약하지 않고, 주문 생성 때는 재고 확인만 한다(모자라면 `Rejected`). 취소된 주문의 늦은 결제·추가 결제는 차감하지 않는다. 환불 때 재고를 자동으로 되돌리지도 않는다 — **[조율자 결정]** 되돌림은 운영자가 재고 조정(`restock`, C03)으로 한다. *(조율자 추정)* |
| 차감 방식 | SKU id 순서로 `UPDATE sku SET stock = stock - :q, stock_revision = stock_revision + 1 WHERE id = :id AND stock >= :q`(`q`는 합산된 양의 정수 수량). **조건부 UPDATE가 1차 보장**이다 — PostgreSQL·MySQL·SQLite 모두에서 성립하고 `RETURNING`이 필요 없다(M0.2 ②와 같은 꼴). `stock >= 0` CHECK는 **2차 안전망**이다: MySQL은 8.0.16부터 CHECK를 집행하고(그 아래는 읽고 무시한다) 키트의 MySQL 하한은 8.0.17이라(`kit_core.E161`이 그 아래를 거부 — 지원 행렬 표기 `8.0.11+`와 별개로 키트 기동 검사가 막는다) 키트가 허용하는 모든 MySQL에서 집행되며, 하한을 낮추면 이 안전망이 사라지고 1차 보장만 남는다는 점을 함께 바꿔야 한다. SKU id 순서는 교착을 **줄일 뿐** 없애지 못한다(다른 트랜잭션이 다른 순서로 잡는 잠금·MySQL 갭 잠금은 막지 못한다) — 교착 오류(PG `40P01`·MySQL 1213)와 잠금 대기 시간 초과는 재고 부족(UPDATE 0행)과 **구별**해 `Transient`로 돌려 트랜잭션 통째로 다시 시도하고, 재고 부족만 `oversold`로 간다. 경합 시험은 PG·MySQL에서만 돈다. *(조율자 추정)* |
| 결제 구독자 | `payments.payment.paid` 구독자의 순서와 커밋 경계. ① **읽기**: 봉투 payload는 id만 싣는다(M0.2 ⑤)이므로 M9 `Payment`를 **읽기 전용 조회**로 읽는다(M15는 `Payment`를 쓰지 않는다). 봉투·`Payment`·`Order`의 테넌트가 모두 같아야 하고 하나라도 다르면 `NotPermitted`다. `order_ref`가 `ord:`로 시작하지 않는 결제는 키트 주문이 아니므로 아무것도 하지 않고 끝낸다(`ProcessedEvent`만 남는다). `Payment.amount` ≠ `Order.total`이면 `NeedsHuman`(차감 없음). ② 잠금은 `Payment`(M9) 뒤 `Order` 순서로 잡고, **세이브포인트 하나** 안에서 `pay`(결제 결속) → SKU id 순서 차감 → `StockMovement`(원인 `sale`, `dedupe_key` = 주문·SKU) 기록을 한다. ③ 차감 UPDATE가 0행이면 **세이브포인트까지만** 롤백한다(앞서 차감한 SKU·`StockMovement`·`pay`가 모두 0으로 돌아간다). 주문 행을 다시 잠가 읽고 상태를 재검증한 뒤 `oversold`를 건다. ④ 세이브포인트 밖에서 **한 트랜잭션으로 함께 커밋**하는 것: 주문 전이(`pay` 또는 `oversold`·`late_pay`)·감사(운영자 알림 기록 포함)·`commerce.order.*` 이벤트 Outbox 행·`ProcessedEvent`(구독자 호출 앞에서 쓰이고, 구독자가 예외로 끝날 때만 함께 롤백된다 — M0.2 ⑤). 그래서 차감·판매 기록은 전부 있거나 전부 없고(둘째 SKU가 모자라면 첫째 SKU 차감·`sale` 기록은 0), 전이·감사·`ProcessedEvent`는 어느 쪽이든 하나로 커밋돼 일부만 남는 상태가 없다. *(조율자 추정)* |
| 멱등 | 같은 결제 사건이 두 번 와도 재고는 한 번만 준다. 겹쳐 건다: `ProcessedEvent`(M0.2 ⑤)·`pay` 간선 `where payment_id IS NULL`·`StockMovement` 유일(주문·SKU·원인). `pay`가 0행이면 그것을 곧바로 「이미 처리됨」으로 삼키지 않고 주문을 다시 읽어 **넷으로 가른다**: ⓐ `Order.payment_id`가 이 결제 id와 같다 → 진짜 중복(같은 결제가 이미 반영됨) → 조용히 무시한다 / ⓑ 상태가 `cancelled` → **`late_pay`**(취소 뒤 늦게 성공한 결제): `cancelled → refund_required`로 보내며 결제를 결속하고 재고는 차감하지 않으며 초과 판매처럼 운영자 알림을 남긴다(「환불 모델」) / ⓒ `payment_id`가 있고 이 결제 id와 다르다 → **추가 결제**: 주문은 그대로 두고 운영자 알림만 남긴다(그 결제의 환불은 운영자가 M9 환불 도구로 한다) / ⓓ 그 밖 → `NeedsHuman`. **[조율자 결정]** ⓑ·ⓒ를 중복처럼 삼키지 않는다. *(조율자 추정)* |
| 초과 판매 | 결제 확정 때 재고가 모자라면 차감 없이 주문을 `refund_required`로 보내고(`oversold`, 결제 결속) 운영자 알림을 남긴다. 키트는 환불을 시작하지 않는다 — 운영자가 M9 환불 도구로 전액 환불하면 아래 「환불 완료 구독자」가 `refunded`로 닫는다. 초과 판매 판정은 이 한 곳(`oversold`)뿐이고, 취소 뒤 늦은 결제(`late_pay`)도 같은 `refund_required`로 간다. *(조율자 추정)* |
| 환불 모델 | **[조율자 결정 — 2판 리뷰로 범위 줄임]** 키트는 환불을 스스로 시작하지 않는다 — 시스템 환불 예외·고정 멱등 키·시스템 행위자·`refunding` 상태는 1판에 없다(자동 환불은 「다음 판」 후보). `oversold`·`late_pay`는 주문을 `refund_required`로 보내고 운영자 알림을 남길 뿐이고, 추가 결제는 주문을 그대로 두고 운영자 알림만 남긴다. **운영자 알림** = 감사(`core.audit`: 사유 `oversold`·`late_pay`·`extra_payment`, 주문 번호, 결제 id)와 운영 로그(`sandcorp_kit.ops` — M9가 24시간 넘게 확정되지 않은 결제·환불을 알리는 길과 같다)이며, 전이와 같은 트랜잭션에서 쓰고 **오류로 던지지 않는다**(던지면 전이·`ProcessedEvent`가 함께 롤백된다). `oversold`·`late_pay`는 이벤트 `commerce.order.oversold`·`late_paid`도 낸다. 환불은 운영자가 M9 환불 도구(M3 `approval="human"`)로 한다 — 결속 결제는 전액만, 추가 결제도 전액만(「환불 정책」). 환불이 `failed`면 주문은 그대로(`paid` 또는 `refund_required`)이고 운영자가 다시 환불한다. |
| M9 연결 | `resolve_order(principal, ident) -> Order(amount, name, currency)`(M9 `@order_resolver("ord")` — 확장 지점은 하나뿐, 주문 소유자 또는 스코프 `commerce.order.manage` 만 결제하게 한다). 키트 해석기는 접두어 `ord:`인 ref만 해석하고 아니면 「내 것이 아님」을 돌려준다 — 해석기가 여럿이면 합치는 일은 앱 몫(데모 `example/`). `pending_payment`가 아닌 주문은 거부한다. 주문당 결제는 하나다: `pay`·`oversold`·`late_pay`가 반영한 결제 id를 `Order.payment_id`에 결속하고, 같은 주문에서 다른 결제가 성공하면 주문은 그대로 두고 운영자 알림만 남긴다(「멱등」 ⓒ — 환불은 운영자가 M9 도구로). 구독자가 무엇을 읽고 어디까지 커밋하는지는 「결제 구독자」, 금액이 `Order.total`과 다르면 차감 없이 `NeedsHuman`(M9 금액 재계산 규약과 같은 불신). 결제는 `payments.gateway` 어댑터와 M9 상태를 그대로 쓰고 M15는 `Payment`를 쓰지 않는다(읽기 전용 조회만). |
| 환불 정책 | M9 「환불 정책」 확장 지점(M9 Django 확장 지점 목록)에 키트가 거는 규칙이다. **훅은 C05가 더했다** — M9 쪽은 `payments/policy.py`(이름 붙여 등록하는 `(결제, 금액) -> None` 검사, 입력은 잠긴 `Payment`·금액이고 요청자는 받지 않는다), 키트 쪽은 `commerce/refunds.py` 이다. **호출 자리(M9 코드로 확인한 사실, `django/src/sandcorp_kit/payments/service.py`)**: `request_refund`의 `transaction.atomic()` 안(:688), `Payment` 행 `FOR UPDATE`(:689) 뒤이고, 같은 멱등 키의 앞 환불을 찾는 갈래(:692–699)가 아닌 새 환불 갈래 안에서 환불 가능액 확인(:709–712) 뒤·`Refund(reserved)` 행 생성(:714–723) 앞이다. 그래서 ① 같은 `idempotency_key` 재요청(앞 환불을 돌려주는 갈래)에는 훅이 불리지 않고 ② 훅이 예외를 던지면 같은 트랜잭션이 통째로 롤백돼 예약 행도 PG 호출도 없고(PG 호출은 커밋 뒤) ③ 훅은 `Payment` 잠금을 쥔 채 불린다. 훅은 `Order` 행을 `select_for_update`로 잠가(잠금 순서 `Payment` → `Order`) 읽고 **검사만 한다** — 주문 전이·쓰기는 하지 않는다. `order_ref`가 `ord:`가 아니면 지나간다(키트 주문의 결제만 대상). 키트 주문이면 — ① **부분 환불은 거부**한다(1판은 전액만, `Rejected`). ② 대상이 주문의 결속 결제(`Order.payment_id`)이면 주문이 `paid` 또는 `refund_required`일 때만 허용하고, `fulfilled`·`refunded`는 PG 호출 **전에** `IllegalTransition`(`Conflict`)으로 거부한다. ③ 주문에 결속 결제가 없으면(`payment_id`가 NULL — `pending_payment`·결제 전 `cancelled`) 그 결제의 환불은 거부한다(환불 사건이 결제 사건을 앞지르지 못한다). ④ 결속된 것과 다른 결제(추가 결제)는 전액이면 허용하고 주문은 건드리지 않는다. **환불과 이행의 직렬화**: `fulfill`도 같은 `Order` 행을 잠근 안에서 결속 결제의 환불 행(예약·요청 중·`unknown`·`completed`)을 **잠금 읽기**로 읽고(MySQL 반복 읽기 스냅숏이 잠금 전 값을 보여 주지 않게) 하나라도 있으면 거부한다. `fulfill`이 먼저 잠그면 훅이 `fulfilled`를 보고 거부하고, 훅이 먼저 예약을 커밋하면 `fulfill`이 그 환불을 보고 거부한다. **환불 결과**: `failed`면 예약이 풀리고 주문은 그대로(`paid` 또는 `refund_required`)이며 운영자가 다시 환불한다. `unknown`은 M9 그대로다 — 예약에 계속 잡혀 있고, 재조회(`reconcile_refunds`)가 PG 취소 합계로 판정하며, 확정하지 못하면 `unknown`으로 남고 24시간 뒤 운영 알림이 나간다 — 지금 M9 알림 조건(`payments/service.py:924`)은 결제 상태가 `UNSETTLED`일 때뿐이라 `paid` 결제의 `unknown` 환불이 빠지므로, **C05가 M9 알림 조건을 고쳤다**(결제 상태와 무관하게 `unknown` 환불이 24시간 넘으면 알림). 그동안 `fulfill`은 거부된다(위). |
| 환불 완료 구독자 | `payments.refund.completed` 구독자는 id만 받으므로 M9 `Refund`·`Payment`를 읽기 전용으로 읽는다. **주문을 바꾸지 않고 끝내는(감사만 남김) 경우**: `ord:`가 아닌 결제 / 봉투·결제·주문의 테넌트가 다름 / 주문의 `payment_id`가 NULL / 대상 결제가 주문의 결속 결제가 아님(추가 결제의 환불). 결속 결제이고 주문이 `paid` 또는 `refund_required`이며 그 결제의 `completed` 환불 합계가 결제 금액과 같을 때만 `refund` 간선(`→ refunded`)을 건다. 합계가 다르면 `NeedsHuman`이다. 이미 `refunded`면 조용히 끝낸다(재전달). 그 밖의 상태(`fulfilled` 등)는 「환불 정책」·`fulfill` 검사가 막으므로 정상 흐름에는 없고 `NeedsHuman`이다. 환불 시작이 정책 훅으로 문지기되므로 결속 전 환불은 PG 호출 전에 거부되고, 순서를 기다리는 재시도(`Transient`)는 두지 않는다. **환불 사건을 다시 전달해도 재고는 바뀌지 않는다**(재고는 `refund` 전이가 건드리지 않는다). |
| 장바구니 | 로그인 사용자·테넌트당 하나(유일 제약). 가격은 담을 때 저장하지 않고 주문 때 현재가로 계산한다. `checkout`은 같은 `create_order`를 부르고 장바구니 비움은 주문 생성과 한 트랜잭션이다. 손님 장바구니는 1판에 없다. *(조율자 추정)* |
| 목록·공개 | 상품 목록·주문 목록은 `ListSpec`(K03 규약), 상품 `cost`·타 사용자 주문은 `read_scope`·허용 목록. 내 주문은 본인만, 운영자는 권한 스코프로 전체. |
| Slot | `commerce.channel`(M0.1, keyed — 키는 채널 이름, `per_tenant`). `ChannelAdapter`: `push_product(product)`, `push_stock(sku, stock, revision)`(`health`는 1판에 두지 않는다 — 호출하는 곳이 없다). `revision`은 `Sku.stock_revision`이고 **(SKU id, revision)이 멱등 키**다 — 어댑터는 자기가 받은 SKU별 최고 `revision`보다 낮거나 같은 쓰기를 무시한다(역순·재전달에 안전). Outbox 작업은 보낼 때 SKU의 **현재** 재고와 `revision`을 읽어 보내므로(작업에 실린 옛 값을 쓰지 않는다) 응답 유실 뒤 재전달이나 옛 작업의 늦은 재시도가 와도 채널에는 최신 재고가 남는다. 어댑터는 `fake`만 1판에 있고 실제 외부 채널 어댑터는 없다. 변경은 Outbox로 보내 채널 실패가 주문·결제를 막지 않는다. 실패는 재시도·미확정(`Uncertain`) 갈래를 쓰고 채널별 마지막 반영(`revision` 포함)을 `ChannelSync`에 남긴다. *(조율자 추정)* |
| 이벤트 | `commerce.order.created`, `commerce.order.paid`, `commerce.order.oversold`, `commerce.order.late_paid`(취소 뒤 결제), `commerce.order.fulfilled`, `commerce.order.cancelled`, `commerce.order.refunded`. 구독하는 외부 이벤트는 `payments.payment.paid`·`payments.refund.completed`. 구독자 효과는 DB 쓰기와 Outbox enqueue뿐(M0.2 ⑤). |
| 오류 | M0.2 ① 갈래: 입력(수량이 양의 정수 아님·통화)·재고 부족·부분 환불 `Rejected` / 없는 상품·주문 `NotFound` / 이미 처리된 전이·중복·환불 문지기에 걸린 상태(`fulfilled` 등)·끝나지 않은 환불이 있는 `fulfill` `Conflict` / 남의 주문·테넌트 불일치 `NotPermitted` / 금액 불일치·환불 합계 부족·결제 결속 충돌 `NeedsHuman` / 채널·PG 일시 실패·교착·잠금 시간 초과 `Transient`. |

**Django**: `kit_commerce`(앱 이름은 조율자 추정 — 다른 앱 `kit_<모듈>` 꼴). 확장 지점 — 판매 채널 어댑터(Slot `commerce.channel`), 가격 계산 훅(기본: SKU 단가 × 수량 합 — 2판이 조정 라인을 더하는 자리), 재고 조정 사유. 레포지토리 계층은 두지 않는다(「넣지 않는 것: Repository 계층」을 따른다) — 서비스 함수와 모델 매니저를 쓴다.
**Spring**: 이번 판에 없다. Spring 은 다음(같은 규약·벡터로 `kit-commerce`를 만드는 것은 별도 판).
**시험 기준**: 전이표 시험(상태 여섯·간선 여섯 모두 성공·거부, 끝 상태 간선 0, `kinds` 빠짐없음) / 상품 하나 → 주문 → fake 결제 완료 → `paid`·재고 감소·재고 기록 / 같은 결제 사건(같은 결제 id) 재전달 → 재고 그대로 / 재고 1개에 두 주문이 결제 → 한쪽만 차감·뒤 주문 `refund_required`·운영자 알림 기록·**환불이 저절로 시작되지 않음(`Refund` 행 0)** → 운영자가 M9 환불(fake) → 환불 완료 → `refunded`, 재고는 앞 주문 몫만 줄어 있음 / 둘째 SKU가 모자란 주문 → 첫째 SKU 차감·`sale` 기록 0, 주문 `refund_required`·알림 감사·`ProcessedEvent`는 함께 커밋 / 결제 대기 주문의 취소와 결제 성공이 장벽으로 겹침 → 어느 쪽이 먼저여도 (결제 먼저: `paid`, 취소 거부 / 취소 먼저: `late_pay` → `refund_required`·운영자 알림·재고 그대로·`Refund` 행 0 → 운영자 환불 → `refunded`) / 한 주문에 다른 결제 둘이 성공 → 주문·재고는 첫 결제 몫 그대로, 둘째는 알림만(`Refund` 행 0)이고 운영자가 둘째를 환불해 완료돼도 주문 그대로 / 환불 정책 훅 — 결속 전(`pending_payment`·결제 전 `cancelled`) 결제의 환불은 PG 호출 전 거부(`Refund` 행 0)·부분 환불 거부·`fulfilled` 주문의 결속 결제 환불 거부·같은 멱등 키 재요청에는 훅이 불리지 않음·훅 예외면 예약 행 없음 / 환불 완료 구독자 — 결속 아닌 결제·NULL `payment_id`·테넌트 불일치·`ord:` 아닌 결제는 주문 그대로, 완료 합계 = 결제 금액일 때만 `refunded`, 재전달에도 재고 그대로 / 환불 `failed` → 주문 그대로(`paid` 출발·`refund_required` 출발 각각)·운영자가 다시 환불 가능 / 환불 `unknown` → 주문 그대로·`fulfill` 거부, 재조회로 `completed`가 되면 `refunded`·확정 못 하면 `unknown`으로 남음 / 예약·요청 중·`unknown`·완료 환불이 있는 주문의 `fulfill` 거부, 이행 뒤 환불 거부(PG 호출 전) / `fulfill`과 환불 요청이 장벽으로 겹침(PG·MySQL) → `fulfill`이 먼저 잠그면 환불은 PG 호출 전 거부, 환불 예약이 먼저 커밋되면 `fulfill` 거부 / 환불 PG 성공 뒤 응답 유실 → 같은 멱등 키로 재요청해도 PG 취소 1회(M9 동작)·환불 완료 사건 재전달에도 재고 그대로 / 수량 0·음수·`bool` 거부·같은 SKU 줄 합산 / 동시 차감 경합·교착 재시도(PG·MySQL) / 옵션 조합 유일·축 4개 거부·옵션 없는 상품 SKU 하나 / 스냅숏(상품명·가격이 바뀌어도 주문 라인 그대로) / 클라이언트 금액 무시 / 결제 금액 ≠ `Order.total` → 차감 없이 `NeedsHuman` / 봉투·결제·주문 테넌트 불일치 거부·`ord:` 아닌 결제 사건 무시 / 장바구니 사용자·테넌트 격리 / 채널 fake에 상품·재고 반영 — 재전달·옛 작업 늦은 재시도 뒤에도 채널에 최신 재고, `revision`이 낮은 쓰기는 무시(최종 효과로 판정, 호출 횟수는 세지 않는다)·채널 실패가 주문을 막지 않음 / 교차 테넌트 접근 거부. 모두 fake 어댑터로 외부 계정 없이, 시험 하나 CPU 1.0초 안에서.
**범위 밖**: 쿠폰·할인, 배송비·배송 추적, 정기구독, 손님(비로그인) 장바구니, 다통화, 세금 계산, 포인트·적립, 리뷰, 실제 외부 판매 채널 어댑터, 채널에서 주문을 가져오는 길, 재고 예약(장바구니·주문 생성 때), 환불 때 재고 자동 복원, 커머스 주문의 부분 환불, 이행 뒤 환불, 키트가 스스로 시작하는 환불(초과 판매·늦은 결제·추가 결제 — 운영자가 M9 도구로 한다), 복식부기 원장(D7) — `StockMovement`는 단순 추가 전용 기록이다.

**다음 판** (경계만 — 1판 코드·티켓에 넣지 않는다):

- **2판 — 쿠폰·배송비.** 1판 모델이 막지 않는 근거: `Order`가 `subtotal`·`adjustment_total`·`total`로 금액 구성을 이미 나눠 두었고(1판은 조정 0), 쿠폰·배송비는 주문 라인과 분리된 **조정 라인**(`OrderAdjustment`)으로 더하면 `OrderLine`의 스냅숏·재고 차감 대상이 흔들리지 않는다. `resolve_order`는 `total`만 돌려주므로 M9와의 연결도 그대로다. 가격 계산 훅이 조정 계산이 들어갈 자리다.
- **2판 후보 — 시스템 시작 자동 환불(초과 판매·늦은 결제·추가 결제).** 실패 재시도 키 규칙·`refunding` 상태가 필요하다 — 1판은 운영자가 M9 도구로 환불한다. 후보 기록일 뿐 2판 범위를 넓히지 않는다.
- **3판 — 정기구독.** 주문 생성(`create_order`)을 주기마다 부르는 상위 개념(`Subscription`)이므로 `Order`·전이표를 바꾸지 않는다. 정기결제(빌링키)는 M9 범위 밖이어서 M9 쪽 확장이 먼저 필요하다.
- **후보 — 손님 장바구니.** `Cart`의 사용자 칸을 null 허용 + 토큰으로 넓히면 된다(유일 제약은 사용자·토큰 각각). 1판에는 없고 다음 판 후보로만 둔다.
- **Spring 은 다음.** 1판은 Django만이다.

### M16 문의함

**목적**: 공개 사이트의 문의를 익명 또는 회원이 접수하면 이름·연락처를 봉인해 저장하고, 직원이 목록에서 보고 처리 완료로 표시하며, 선택으로 메일 답장을 보낸다. 접수 사건을 내 앱이 다른 곳으로 넘길 수 있게 하되 넘기는 일 자체는 모듈 밖이다. 첫 적용 앱은 앱 B(평문 저장 → 봉인 이전, 아래 「앱 이전 길」)이고 앱 A(받아서 다른 앱으로 전달만)도 같은 모듈 위에 얹을 수 있다. 아래에서 표시가 없는 것은 대표 결정(답장은 처리 표시 + 선택 메일 답장, AI 초안·승인 답장은 모듈에 넣지 않는다 — 예제 앱에 남는다)이거나 기존 규약의 되풀이다. *(대장 추정)* 은 대장이 지시서에 적은 추정이고, *(작업자 추정)* 은 이 설계 작업이 가장 작은 안으로 정한 세부다 — 둘 다 리뷰에서 바뀔 수 있다.

| 규약 | 내용 |
|---|---|
| 경계 | 모듈이 하는 일은 접수·봉인 저장·처리 표시·답장 메일·접수 사건·보관·열람 기록이다. **모듈 밖**(앱 어댑터): 다른 사이트로 넘기는 전달 대기열, 서버 간 공유 비밀 입구, 종류별 담당 배정, AI 초안·승인 답장(예제 앱 `booking/inquiries.py` 에 남는다). 모듈은 앱이 그것을 얹을 수 있게 막지 않는 경계만 둔다 — 접수 사건 `inquiry.inquiry.received`(payload id 만)를 앱이 구독해 자기 Outbox 작업으로 전달하고, 원문이 필요하면 `privacy.reveal`(스코프 + 사유, 접속기록 `reveal`)을 지난다. 전달 상태 칸은 `Inquiry`에 두지 않는다 — 앱 표에 둔다. *(대장 추정)* |
| 모델 | 모두 `TenantScoped`(단일 사이트는 기본 테넌트 — 같은 코드가 돈다). `Inquiry`(기본 키 ULID): `submitter_sub`(회원이면 주체 `sub`, 익명이면 빈 문자열 — 회원 모델 FK 를 두지 않는다), **`name`·`email`·`phone`·`contact`·`body`(`EncryptedField`, 처음부터 봉인, 다섯 다 같은 `on_failure` 규칙 — 본문·연락처 원문은 `pii=text`(M13 의 자유 글 종류 — 통째 `***`), 이름·이메일·전화는 `pii=name·email·phone`)**, `kind`, `status`, `received_at`·`answered_at`·`closed_at`, `handled_by`(처리한 주체 `sub`), `reply_message_id`(답장 메일의 notify `Message` id, FK 아님), `external_ref`(앱 이전용, null 허용 — (테넌트, `external_ref`) 유일 제약, null 은 여럿이어도 된다). `SubmitAttempt`(시도 표, 아래 「스팸 제한」). 교차 테넌트 FK 금지·`tools/check_tenancy.py` 통과. 부분 유일 인덱스는 MySQL 에 없으므로 일반 유일 제약만 쓴다. 한 모델에 익명·회원 둘 다 — `submitter_sub` 가 있고 없고일 뿐이다. *(대장 추정 — 모델 하나·봉인 처음부터·`TenantScoped`. 본문 봉인은 대장 결정(2026-12-05), 아래 「입력」. 연락처를 `email`·`phone` 둘로 나눈 것은 작업자 추정: 답장 메일이 어디로 가는지 모호하지 않게 한다. 이메일·전화로 쓸 수 없는 자유 글 연락처는 봉인 열 `contact`(연락처 원문, 0.9.1 · #295)에 그대로 남긴다)* |
| 입력 | 이름 필수(1–100자). 이메일·전화·**연락처 원문(`contact`, 0–200자)** 중 **하나 이상**(이메일은 소문자 정규화·형식 검사, 전화는 M0.2 ⑥ `PhoneNumber` 로 파싱해 `canonical` 저장). 원문만 오면 그 글 전체를 이메일로, 아니면 전화로 읽어 보고 읽히면 그 칸도 채우며 원문은 그대로 남긴다(안 읽혀도 오류가 아니다). 셋 다 비면 이전과 같은 오류(`email`·`phone` `required`). 원문은 `inquiry.read_contact` 칸이고 `reveal_reason` 이라 열람에 사유가 필수이며 검색·필터·정렬은 없다. 이메일이 없는 문의의 메일 답장은 `Rejected`(`email` `required`)이고 관리 화면은 답장 단추 대신 원문 열람을 보인다. 본문 필수 1–`BODY_MAX`자(기본 4000). `kind` 는 설정 `INQUIRY["KINDS"]` 에 선언한 값만(선언이 없으면 `general` 하나) — 앱 B 의 종류 아홉 개는 앱이 그 목록으로 선언한다. 모자라거나 틀리면 `Rejected`(`fields`). **본문도 이름·연락처와 같이 봉인한다**(`EncryptedField`, `on_failure` 규칙 같음 — 열이 `TextField` 라 암호문 길이 제약이 없고, 평문 길이 `BODY_MAX` 검사는 봉인 전에 서비스가 한다). 본문은 목록·상세·admin·MCP·내보내기에서 마스킹 값만 나가고 원문은 `privacy.reveal` + 사유(접속기록 `reveal`)로만 읽으며, 본문 검색(`q`)은 없다. *(**대장 결정(2026-12-05)** — 까닭: 문의는 하루 몇 건이라 본문 검색이 필요 없고, 본문에 연락처·민감 정보가 흔해 평문 1년 보관 위험을 받지 않는다)* |
| 상태 | M0.2 ② 전이표. 상태 셋: `open`(접수)·`answered`(직원이 처리했다고 표시한 상태 — 메일이 나갔는지는 뜻이 아니고 연결 Message 의 상태로 따로 본다, 아래 「답장」)·`closed`(더 처리하지 않음 — 스팸·중복·답장 불필요). `kinds`: OPEN = `open`·`answered`, DONE = `closed`. 간선 둘: `answer` `open → answered`(`answered_at`·`handled_by` 를 같은 UPDATE 에서) / `close` `{open, answered} → closed`(`closed_at`). 끝 상태에서 나가는 간선은 두지 않는다. **`answer` 뒤 `close` 는 정상 흐름이라 연속 성공을 허용한다**(각 간선은 자기 출발 집합을 조건으로 한 조건부 UPDATE). 두 연결이 같은 행에 `answer`·`close` 를 겹치면 결과는 둘 중 하나다 — (a) `answer` 성공 → `close` 도 성공, (b) `close` 먼저 → `answer` 는 `Conflict`. 어느 쪽이든 최종은 `closed` 이고 같은 간선이 두 번 성공하는 일·둘 다 `Conflict` 인 일은 없다(version guard 는 두지 않는다 — 전이 하나가 한 행을 한 번만 바꾸는 조건부 UPDATE 로 충분). 순수 함수 `can(status, edge)`와 전이표 시험(상태 셋·간선 둘 모두 성공·거부, 끝 상태 간선 0, `kinds` 빠짐없음, 겹친 `answer`·`close` → 위 (a)·(b) 둘 중 하나만 — PG·MySQL)은 M0.2 ② 꼴이고, 상태는 `StateMachine` 한 군데에서만 바꾼다. 오류는 `IllegalTransition(Conflict)`. 전이표는 `spec/vectors/inquiry/transitions.json`. *(대장 추정 — 상태 이름·시각 필드)* |
| 접수 | 서비스 `submit(submission, *, ip, principal=None)` 한 곳이 모든 접수의 입구다 — 한도·honeypot·검증·저장·감사·사건이 이 함수 안에 있다(HTTP 는 얇은 어댑터). 순서: ① 시도 한 번 셈(아래, 별도 트랜잭션) → 한도 넘으면 `Transient` 429 ② honeypot 채워짐 → 저장 없이 평소와 같은 응답 ③ 검증 → 저장·감사 `inquiry.submitted`(id 만)·사건 `inquiry.inquiry.received`를 **한 트랜잭션**으로. HTTP `POST /kit/inquiry/submit/` — 익명 허용, 세션·토큰 주체가 있으면 `submitter_sub` 를 채운다. 세션 쿠키가 실린 요청은 M2 CSRF 경계를 지나고 못 지나면 403(익명으로 떨어뜨려 받지 않는다). 다중 테넌트에서 테넌트 문맥이 없으면 `NoTenantContext`. 응답은 접수 번호를 주지 않고 `{"status": "received"}`만 — 익명이 번호로 다른 접수를 더듬지 못한다. *(작업자 추정)* |
| 스팸 제한 | honeypot + IP 제한. **honeypot**: 설정한 이름(`INQUIRY["HONEYPOT_FIELD"]`, 기본 `website`)의 입력이 비어 있지 않으면 사람이 아니다 — 저장·사건·알림 없이 정상과 같은 응답을 주고(봇이 알아채지 못하게), 시도 횟수에는 센다. **IP 제한**: `SubmitAttempt`(`TenantScoped`; `key` = `<IP 해시>:<창 번호>` 유일 · `count` · `expires_at`) 에 창마다 한 행을 원자 증가시킨다(① INSERT, 유일 충돌이면 무시 — 자기 문장 하나로 끝낸다 ② `UPDATE … count = count + 1` ③ 올린 뒤 값을 읽는다. 프로세스가 여럿이어도 같은 DB 를 센다. 예제 `django/example/public/limits.py` 의 「UPDATE → 0행이면 INSERT → 충돌이면 다시 UPDATE」를 그대로 올리지 않은 것은 MySQL(REPEATABLE READ)에서 충돌한 요청들이 공유 잠금을 쥔 채 배타 잠금을 기다려 교착(1213)하기 때문 — Q03 경합 시험에서 잡았다). 설정 `INQUIRY["LIMIT"] = {"WINDOW": 900, "MAX": 5}`(기본 15분 5회, 앱 A 와 같은 값 — 앱 B 의 1시간 5회는 `WINDOW: 3600`). 넘으면 `Transient`(HTTP 429 `rate_limited`, `Retry-After` = 창이 끝날 때까지 초). **IP 해석은 audit 의 규칙**(`audit.ip.client_ip` — `SANDCORP_KIT["AUDIT"]["TRUSTED_PROXIES"]` 밖에서 온 `X-Forwarded-For` 는 믿지 않는다)을 그대로 쓰고 제한용으로 따로 해석하지 않는다. 키는 IP 의 HMAC(`SECRET_KEY` + 고정 문자열) 24자 — **`SubmitAttempt`·모듈의 로그·오류에는 원본 IP 가 없다**(해시만; 이 보장은 이 표와 모듈 출력에만 걸린다). 접수 감사 `inquiry.submitted` 에 실리는 IP 는 audit 의 `IP_STORAGE`(기본 `raw`)를 **그대로 따른다** — 원본을 남기지 않으려면 앱이 `IP_STORAGE` 를 `hash`·`truncate`·`omit` 로 둔다(모듈이 감사 설정을 덮지 않는다). 시도는 입력 오류로 접수가 롤백돼도 남아야 하므로 접수 트랜잭션보다 **먼저 자동 커밋**(autocommit)으로 센다. **바깥 트랜잭션 안에서는 부르지 못한다** — 바깥 `atomic` 안이면 시도 증가가 바깥 롤백(예: 429 를 예외로 올려 `ATOMIC_REQUESTS` 가 되돌림)과 함께 사라져 한도가 무력해지므로, `submit` 은 `connection.in_atomic_block` 이 참이면 `KitConfigError` 를 올린다(HTTP 어댑터 뷰는 `non_atomic_requests` 로 표시해 `ATOMIC_REQUESTS` 앱에서도 돈다; 접수 본체는 `submit` 이 자기 `atomic` 을 연다). 이 안(감지·거부)을 고른 근거: 별도 DB 연결로 독립 커밋하는 안은 연결 별칭 설정·연결 하나 더(풀·`CONN_MAX_AGE`)·SQLite 메모리 시험 DB 가 연결마다 갈리는 문제를 모듈이 떠안아야 하지만, 거부는 한 줄 검사이고 잘못 쓴 호출이 조용히 한도를 잃는 일을 없앤다. 시험 환경은 시험 설정에서만 `INQUIRY["LIMIT"]["ALLOW_ATOMIC"] = True`(기본 `False`, `kit_check` 가 운영 설정에서 `True` 이면 오류)로 TestCase 의 바깥 `atomic` 을 허용하고, 감지·롤백 시험만 `transaction=True` 로 `False` 에서 돈다. 만료 행은 주기 작업 `inquiry.attempts.purge`(M12, 매일)가 지운다. 키트는 일반 rate limit 도구를 두지 않는다(M0.2 「넣지 않는 것」 그대로) — 이 표는 문의 접수 전용이고, 공개 데모의 쓰기 한도(K33 `public/limits.py`)는 전역 표라 그대로 예제에 둔다. 예제 `public.errors.RateLimited`(`rate_limited` 429)는 같은 code 를 두 클래스가 선언하면 `kit_core.E101` 이라 이 모듈의 `inquiry.errors.RateLimited`(`Transient` 갈래) 하위로 둔다(응답은 그대로 — Q03 에서 고침). *(대장 추정 — 방식·IP 해시 키·창·횟수 설정. 변경 한도·429 갈래는 작업자 추정)* |
| 사건·알림 | 접수 때 사건 `inquiry.inquiry.received`, 처리 때 `inquiry.inquiry.answered`·`closed`(M0.2 ⑤ `emit` — payload 는 id 만, 개인정보를 봉투에 넣지 않는다). **채널은 앱이 고른다**: 앱이 구독자를 달아 원하는 일(채팅 알림·다른 앱으로 전달)을 한다. 모듈이 기본으로 주는 것 하나 — 설정 `INQUIRY["NOTIFY"] = {"TEMPLATE": "<알림 템플릿 키>", "TO": [...]}` 가 있으면 접수 사건 구독자가 M6 `notify.send` 로 직원에게 알린다(채널은 템플릿·`notify.channel` 라우팅이 정한다). **알림 제목·본문·`vars` 에는 개인정보가 없다** — `id`·`kind`·`received_at`·관리 화면 주소뿐이고 이름·연락처·본문 조각은 어디에도 들어가지 않는다 — 본문은 봉인돼 있어도 사건 payload·알림 `vars` 에 싣지 않는다(시험이 모든 `vars`·제목·본문을 대조한다). 알림은 구독자(Outbox)에서 일어나므로 **알림이 실패해도 접수는 이미 커밋돼 있다** — 실패는 어디서 났느냐로 길이 갈린다: 알림을 쌓지 못한 실패(템플릿 없음·일시 장애)는 구독 행이 재시도·`dead`·운영 알림으로 가고, 쌓은 알림을 채널 어댑터가 못 보낸 실패는 notify `Message` 가 재시도·`failed` 로 처리한다(그때 구독 행은 이미 끝났다). 사건을 다시 배달받아도 알림은 받는 이마다 한 건이다(notify 키 `inquiry.notify:<문의 id>:<받는 이 해시>`). *(대장 추정)* |
| 답장 | 처리 표시 + 선택 메일 답장(M6 `notify`). **두 뜻을 가른다**: `answered` 는 직원이 처리했다고 표시한 상태일 뿐 메일이 나갔다는 뜻이 아니다 — Outbox 에 쌓은 것과 보낸 것은 다르다. **메일 발송 상태**는 `reply_message_id` 가 가리키는 notify `Message` 의 상태(`queued`·`sending`·`accepted`·`delivered`·`failed`·`cancelled`·`unknown`)에서 읽는 파생 칸 `reply_status` 다(저장하지 않는다): 메일 없음 · 대기(`queued`·`sending`) · 발송됨(`accepted`·`delivered`) · 실패(`failed`·`cancelled`) · 확인 필요(`unknown`) — 값은 `none`·`pending`·`sent`·`failed`·`needs_check`. 관리 목록·상세·admin 이 이 칸을 보이고 `reply_status` 로 거를 수 있다(실패·확인 필요 건을 운영자가 찾는 길). 서비스 `answer(principal, id)`(메일 없이 `answered`), `reply(principal, id, body, *, idempotency_key)`, `close(principal, id)`. `reply` 의 순서: ① 권한(`inquiry.handle`)·테넌트(남의 문의 `NotFound`) ② **완료 기록을 상태 검사보다 먼저** 본다 — 이 호출이 만들 notify 키는 호출자 키를 그대로 쓰지 않고 `inquiry.reply:<문의 id>:<호출자 키>`(호출자 키 최대 100자, 넘으면 `Rejected`)이며, 그 키의 `Message` 가 이미 있으면 **결속을 확인**한다 — `Message` 의 테넌트·`related`(= 이 문의)·`recipient`(= 복호한 이메일)·`vars.id`·`vars.body`(= 이번 요청)가 모두 맞으면 **앞 결과를 그대로 돌려주고**(전이·재발송 없음, 커밋 직후 응답이 사라진 뒤의 같은 재호출이 문의가 이미 `answered` 라는 이유로 `Conflict` 가 되지 않는다), 하나라도 어긋나면 `Conflict`(`idempotency_conflict`, 메일·전이 0 — 다른 문의나 다른 본문에 같은 키를 쓴 호출·모듈 밖이 같은 notify 키를 먼저 쓴 경우) ③ 완료 기록이 없을 때만 상태를 본다: `open` 이면 첫 답장, `answered` 이면 아래 재전송, `closed` 는 `Conflict` ④ 이메일이 없으면 `Rejected`(`fields={"email": ["required"]}`, 전이 없음 — `answer` 만 된다)·복호 실패면 `NeedsHuman` ⑤ `notify.send(<REPLY_TEMPLATE>, to=<복호한 이메일>, vars={body, id}, related=inquiry, idempotency_key=<위 키>)` 로 쌓고 `answer` 간선 + `reply_message_id` 를 **한 savepoint 안에서** 한다 — ⓐ `notify.send`(Message·Outbox) ⓑ 조건부 UPDATE(첫 답장은 `WHERE id=<문의> AND status='open'` 으로 `answered`·`answered_at`·`handled_by`·`reply_message_id=<새 Message>` 를 한 번에, 재전송은 아래 조건). **1행이면** savepoint 를 풀어 바깥 트랜잭션과 함께 커밋한다. **0행이면 먼저 그 savepoint 를 롤백**해(이번 호출이 만든 Message·Outbox 를 지운다 — 롤백 없이 ②로 가면 자기가 방금 만든 미완료 Message 가 결속 확인을 통과해 성공으로 오인된다) 문의를 다시 읽고 **이미 성공한 다른 호출**의 기록만 본다: 문의의 `reply_message_id` 가 가리키는 Message 의 notify 키가 이 호출의 키(`inquiry.reply:<문의 id>:<호출자 키>`)이고 결속이 맞으면 그것을 앞 결과로 돌려주고(같은 키 동시 호출도 한 통 — 두 번째 `notify.send` 는 첫째 커밋 뒤 기존 Message 를 돌려받아도 이 UPDATE 가 0행이라 같은 길로 온다), 아니면 지금 상태로 판정한다 — `closed` 이거나 다른 키·다른 재전송이 먼저 성공했으면 `Conflict`(패자의 메일은 커밋되지 않는다). **재전송**(운영자가 실패 메일을 다시 보내는 길): `answered` 이고 현재 `reply_message_id` 의 메일이 `failed`·`cancelled` 일 때만 같은 문의에 **새 `idempotency_key`** 로 `reply` 를 허용한다 — 새 `Message` 를 쌓고 `reply_message_id` 를 `WHERE id=<문의> AND status='answered' AND reply_message_id=<옛 id>` 조건부 UPDATE 로 바꾼다(현재 상태와 옛 id 를 함께 검사 — 그 사이 `close` 됐거나 다른 재전송이 먼저 바꿨으면 0행이고 위 savepoint 롤백으로 새 메일을 지운다; 상태 전이 없음, 옛 `Message` 는 `related` 로 남는다). `unknown` 이면 `NeedsHuman`(notify 의 사람 확인으로 보냈는지 가린 뒤에 다시), `queued`·`sending`·`accepted`·`delivered` 이면 `Conflict`(이미 나갔거나 나가는 중). 메일 없이 `answer` 만 된 문의에 `reply` 는 `Conflict`. `answer` 는 `open` 이 아니면 `Conflict`. notify 가 설치돼 있지 않으면 `reply` 는 501 `feature_unavailable`(`answer`·`close` 는 된다). SMS·알림톡 답장은 1판에 없다 — 이메일 하나. 받는 이의 메일 주소는 notify `Message` 에 남으므로 보관 정책의 `subject_links` 로 같이 파기한다. 답장 본문은 문의에 저장하지 않는다(notify 메시지에만 있다). |
| 보관 | 모듈이 `ready()` 에서 `RetentionPolicy("inquiry.keep", Inquiry, basis_field="received_at", period="1y", action="delete", subject_links=<그 문의의 notify Message>)` 를 등록한다(M13 — 주기 작업 `kit_jobs` 가 없으면 등록 오류). 기본 1년(앱 A 의 `keep_1y` 와 같은 값), 설정 `INQUIRY["RETENTION"]` 으로 바꾼다. 상태와 무관하게 접수 시각 기준이다. **파기 연결 확장 지점**: 모듈이 직접 아는 딸린 데이터는 notify `Message`(`related` 로 찾음) 하나다. 앱이 문의의 사본·파생물을 다른 표에 두면(예: 예제의 AI 초안 흐름이 `AiRun` 입력·출력과 `Proposal.payload`·`draft_text` 에 본문·답장 초안을 복사) 그 앱 어댑터가 모듈의 확장 지점 `inquiry.retention.LINKS`(Registry — 정책의 `subject_links` 가 모듈의 notify 연결 뒤에 차례로 부르는 함수 모음, 앱 적재 때만 등록)에 `Inquiry` 용 함수를 **같은 변경에서** 더한다 — 함수는 문의를 받아 파기할 행(`AiRun`·`Proposal` 등)을 돌려주고, 파기 원장에 연결 종류별 건수가 남는다. 모듈은 AI·승인 모듈을 import 하지 않는다(의존 방향은 어댑터 → 모듈). 연결이 빠진 사본이 남지 않도록 어댑터가 사본을 만드는 시험과 파기 시험이 한 쌍이다(Q08). *(대장 추정)* |
| 열람 기록 | 관리 화면(admin)·관리 HTTP 의 목록·상세 조회는 `AccessLog`(M13)에 `view` 한 줄(목록은 `count`, 상세는 `target_id`)을 남기고, 처리(`answer`·`reply`·`close`)는 `update`, 원문 열람은 `reveal`, 앱 이전 가져오기는 `import` 한 줄(건수). 원문은 어느 열에도 없다. 어느 입구에 걸리는지는 아래 「입구 표」. *(대장 추정)* |
| 관리 화면 | Django admin 은 `ReadOnlyAdmin`(M0) 바탕 — 목록·필터(`status`·`kind`·접수 기간)·처리 완료 액션(`answer`)·닫기 액션(`close`)만 있고 추가·수정·삭제는 없다. 이름·이메일·전화·연락처 원문·본문은 마스킹한 표시 칸만 올리고 암호문·원문 칸은 올리지 않으며, `search_fields`·`list_filter`·`ordering`·내보내기에 봉인 열이 들어가지 않는다. 액션은 모델을 직접 고치지 않고 서비스 함수를 부른다(상태 쓰기 검사기). 메일 답장은 admin 에 없다(HTTP·서비스만). *(대장 추정 — 목록·필터·처리 완료만)* |
| 권한 | 스코프(M1): `inquiry.read`(목록·상세, 이름·연락처 제외 필드 — 본문은 마스킹 값), `inquiry.read_contact`(이름·이메일·전화·연락처 원문의 **마스킹한** 값 — 없으면 그 필드가 출력·검색·필터·정렬 모두에서 빠진다, K03 규칙), `inquiry.handle`(`answer`·`reply`·`close`), `inquiry.import`(앱 이전 가져오기). 원문은 `privacy.reveal` + 사유(M13 그대로). 공개 접수에는 스코프가 없다. *(작업자 추정 — 스코프 이름·나눔)* |
| 목록·공개 | 목록·상세는 `ListSpec`(K03 규약): 검색·필터는 `kind`·`status`·`received_at`·`submitter_sub` 만 — 본문 검색 `q` 는 없다. **봉인한 열(이름·이메일·전화·연락처 원문·본문)은 검색·필터·정렬에 쓸 수 없다**(400 `invalid_filter`). 정렬 끝에 `id`. MCP 목록 도구가 같은 정의를 쓰게 앱이 `ModelToolset` 으로 건다(앱 B 의 MCP 목록·처리 표시 도구가 이 꼴이다). |
| 이벤트 | `inquiry.inquiry.received`, `inquiry.inquiry.answered`, `inquiry.inquiry.closed`. 구독하는 외부 이벤트는 없다. 구독자 효과는 DB 쓰기와 Outbox enqueue 뿐(M0.2 ⑤). |
| 오류 | M0.2 ① 갈래: 입력(이름·연락처·본문·`kind`·답장할 이메일 없음) `Rejected` / 없는 문의·다른 테넌트의 문의 `NotFound` / 이미 처리된 전이·끝난 문의에 `answer`·`reply`·`close` `Conflict`(`IllegalTransition`) / 스코프 없음·세션 CSRF 실패 `NotPermitted` / 접수 한도 `Transient`(429, `retry_after`) / 복호 실패한 필드의 원문 열람·복호 못 하는 이메일로의 `reply` `NeedsHuman` / notify 없음 `FeatureUnavailable`(501). |

**복호 실패를 견디는 봉인 필드 — privacy 로 올린다.** *(대장 추정에 대한 판단)* 앱 A 가 쓰는 「읽을 땐 `Unreadable` 표지, 다시 저장할 땐 원본 암호문 유지」 필드를 문의함 전용으로 두지 않고 M13 `EncryptedField` 의 옵션(`on_failure="unreadable"`, 기본은 지금대로 `raise`)으로 올린다(위 M13 「복호 실패 표지」 행, 코드는 `core/encfields.py` 그대로). 근거: ① 문제는 문의함만의 것이 아니다 — 키 운영 제거(`retire`)·백업 복원·키 분실이면 어느 봉인 열이든 목록 한 줄 때문에 화면 전체가 `DecryptionFailed` 로 무너진다. ② 문의함 전용 필드로 두면 봉인 필드가 두 종류가 되어 `rotate`·`reindex`·마스킹·`ListSpec` 의 봉인 열 규칙이 두 길로 갈라진다(「규칙이 한 입구에만」 꼴). ③ 기본을 `raise` 로 두므로 웹훅 비밀처럼 닫혀야 하는 열의 동작은 하나도 바뀌지 않는다 — 켜는 쪽(문의함의 이름·이메일·전화·연락처 원문)만 명시한다. ④ 값 객체가 원본 암호문을 들고 있어 `get_prep_value` 한 곳에서 되쓰므로 호출자가 따로 지킬 규칙이 없다. 치르는 값: 표지가 원문처럼 흘러가지 않게(마스킹·내보내기·`reveal`·알림 `vars`·AI 입력) 점검이 필요하고, 그 시험이 Q02 의 완료 조건이다.

**입구 표** — 규칙마다 걸려야 하는 입구를 모두 적고, 입구마다 성공·거부 시험을 둔다(M0.2 공통 완료 조건 ①과 같다).

| 입구 | 봉인 | 제한(honeypot·IP) | 권한 | 열람 기록 | 감사·사건 |
|---|---|---|---|---|---|
| 공개 접수 HTTP `POST /kit/inquiry/submit/` | 이름·이메일·전화·연락처 원문·본문이 저장 때 봉인(DB 열은 암호문) | 걸림 — `submit` 이 한다 | 없음(익명 허용), 세션이면 CSRF | 해당 없음(조회 아님) | 감사 `inquiry.submitted`·사건 `received` |
| 서비스 `submit`(앱 코드·다른 모듈·시험) | 같음 | **같음** — `ip` 인자 필수, 빈 값은 `unknown` 한 칸으로 센다(건너뛰지 않는다). 바깥 `atomic` 안에서 부르면 `KitConfigError` | 없음 | 해당 없음 | 같음 |
| 관리 HTTP 목록·상세 `GET /kit/inquiry/`·`/<id>/` | 응답에 암호문·원문 없음(본문 포함 마스킹 값만, 복호 실패는 표지) | 해당 없음 | `inquiry.read` + **필드별** `inquiry.read_contact`(없으면 이름·이메일·전화·연락처 원문 필드가 응답·검색·필터에서 빠짐) | `view` 한 줄(목록 `count`·상세 `target_id`) | 없음 |
| 원문 열람(`privacy.reveal` HTTP) | M13 그대로 — `privacy.reveal` + 사유(본문 원문도 이 길뿐) | 해당 없음 | `privacy.reveal` | `reveal` 한 줄 | 감사 `privacy.revealed` |
| 처리 HTTP `POST /kit/inquiry/<id>/answer`·`reply`·`close` | 답장 때만 이메일을 복호해 notify 로(같은 키 재호출은 앞 결과, 실패 메일은 새 키로 재전송) | 해당 없음 | `inquiry.handle` | `update` 한 줄(`detail.edge`·`reply` 는 `resend` 도) | 감사 `inquiry.answered`·`replied`·`reply_resent`·`closed`, 사건 `answered`(첫 답장 포함, 재전송은 없음)·`closed` |
| 접수 알림 구독자(`inquiry.notify`, 접수 사건) | 봉인 열을 읽지 않는다 — `id`·`kind`·`received_at`·주소만 | 해당 없음(접수는 이미 한도를 지났다) | 구독자 주체(스코프 없음 — DB 쓰기와 Outbox 뿐) | 해당 없음 | 감사·사건 없음, notify `Message`(`related`=문의) |
| Django admin 목록·상세·액션 | 마스킹한 표시 칸만(본문 포함) — 암호문·원문 칸 없음, 검색·필터·정렬·내보내기에 봉인 열 없음 | 해당 없음 | Django 권한 **그리고** 키트 스코프(`inquiry.read`·`inquiry.handle`, 연락처 칸은 칸마다 `inquiry.read_contact`) — 스코프 없는 staff 는 거부. 세션 주체의 스코프는 `request.user` 에서 한 곳(admin 의 주체 어댑터)이 `Principal` 로 산출한다(멤버십의 역할 → 실효 스코프, `perm.effective.with_scopes`) | 목록·상세 `view`, 액션 `update` | 액션은 서비스 함수라 감사·사건 같음 |
| 앱의 MCP 도구(`ModelToolset`, 앱이 건다) | `ListSpec` 마스킹 그대로(본문도 마스킹, 본문 검색·필터 없음) | 접수 도구는 두지 않는다(공개 접수는 MCP 로 열지 않는다) | 도구 스코프 ∩ `inquiry.read`·`inquiry.handle` | `view`·`update` 한 줄 | 처리 도구는 `answer`·`close` 서비스를 지나 같음 |
| 앱 이전 가져오기 `import_record`(서비스·앱의 일회 명령) | 필드가 봉인 | 걸리지 않는다(사건·알림도 없다) — 대신 스코프 + 값·시각·상태 결속 검사 | `inquiry.import` | 가져온 행마다 `import` 한 줄(건수 1) | 감사 `inquiry.imported`, 사건 없음 |
| 보관 파기 작업(M13·M12) | 해당 없음 | 해당 없음 | 작업 주체 | 파기 원장(`PurgeLog`·`PurgeLedger`) | `privacy.purged` |
| 관리 명령 | 모듈은 명령을 두지 않는다 — 봉인 관리는 `kit_privacy rotate`·`reindex`, 재전송은 앱 쪽 | — | — | — | — |

**앱 이전 길** *(작업자 추정)* — 앱 B 는 문의 원본을 평문 열로 갖고 있다. 모듈이 마이그레이션을 줄 수는 없다(옛 표는 앱의 것이다). 모듈이 주는 도움 함수는 **`import_record(principal, record)` 하나**다: `ImportedInquiry(external_ref, name, email, phone, contact, kind, body, received_at, status, answered_at, closed_at)` 를 받아 새 표에 쓰며, 봉인(이름·이메일·전화·연락처 원문·본문)은 모델 필드가 하고, `external_ref`(옛 행 번호) 유일 제약 덕에 다시 돌려도 같은 행을 건너뛴다(멱등). 사건·알림·IP 한도는 걸지 않고(옛 문의를 새 접수로 알리지 않는다), 이력의 시각·상태(`handled_at` 이 있으면 `answered`)를 주어진 대로 한 번에 쓴다 — 전이표는 `imported={answered, closed}` 선언을 `check_initial(…, imported=True)` 로 거쳐 새 행으로만 들어오고(가져온 뒤는 보통 전이표), 전이표를 우회하는 길이므로 `answer`·`close` 와 달리 **`inquiry.import` 스코프 + 아래의 값·상태 검사**를 하고 감사 `inquiry.imported`·접속기록 `import` 를 남긴다. **가져오기가 검사하는 것**(접수 `submit` 과 같은 검증 + 이력 결속, 어긋나면 그 행만 `Rejected`·**보정하지 않는다**): ① 값 — `kind` 는 `INQUIRY["KINDS"]` 에 선언된 것(옛 종류는 앱 명령이 `KINDS` 에 선언하거나 매핑해서 넘긴다), 이름 1–100자, 이메일 형식, 전화는 `PhoneNumber` 파싱, 본문 1–`BODY_MAX`자(길면 자르지 않고 거부), 이메일·전화·연락처 원문 중 하나 이상(원문만이면 읽어 채움, 접수와 같다) ② 시각 — `received_at` 은 미래(지금 + 5분)가 아니고, `answered_at`·`closed_at` 은 있으면 `received_at` 이상이며 둘 다 있으면 `closed_at ≥ answered_at` ③ 상태 결속 — `open` 은 `answered_at`·`closed_at` 둘 다 없음 / `answered` 는 `answered_at` 필수·`closed_at` 없음 / `closed` 는 `closed_at` 필수(`answered_at` 은 선택 — 처리 없이 닫은 스팸·중복). 그래서 `answered_at` 없는 `answered`·`closed_at < received_at`·미래 `received_at` 은 모두 `Rejected` 이고, 앱의 일회 명령이 행 단위 거부 사유를 보고서로 모아 앱이 옛 데이터를 고쳐 다시 돌린다(`external_ref` 멱등 덕에 이미 들어간 행은 건너뛴다). 순서: ① 앱이 `kit_inquiry` 를 설치하고 키(`KIT_ENCRYPTION_KEYS`)·`INQUIRY["KINDS"]`(옛 종류 아홉 개)를 선언 ② 앱의 일회 관리 명령(마이그레이션 안이 아니라 — 진행률·재시도·키 오류를 보려면 명령이 낫다)이 옛 평문 행을 읽어 `import_record` 로 새 표에 넣는다 ③ 건수·표본을 대조한 뒤 배포를 한 판 지나 **다른 배포에서** 옛 평문 열·표를 지운다(되돌릴 수 있게). 옛 입구(POST·공유 비밀)는 앱이 `submit` 어댑터로 갈아 끼우되 서버 간 공유 비밀 입구는 모듈 밖 앱 어댑터로 남는다.

**Django**: `kit_inquiry`(앱 이름은 대장 추정). 확장 지점 — 종류 목록(`INQUIRY["KINDS"]`)·접수 알림 템플릿·답장 템플릿·사건 구독자(앱이 전달·채팅 알림을 다는 자리)·보관 기간. 외부 효과(메일)는 M6 의 Slot(`notify.channel`)이 이미 가지고 있고 모듈이 새 Slot 을 더하지 않는다 — 모듈이 부르는 외부 효과는 notify 하나뿐이고 notify 에는 `fake` 가 있다. 레포지토리 계층은 두지 않는다(「넣지 않는 것: Repository 계층」을 따른다) — 서비스 함수와 모델 매니저를 쓴다.
**Spring**: 이번 판에 없다. Spring 은 다음(같은 규약·벡터로 `kit-inquiry` 를 만드는 것은 별도 판).
**시험 기준**: 전이표 시험(상태 셋·간선 둘 모두 성공·거부, 끝 상태 간선 0, `kinds` 빠짐없음, 겹친 `answer`·`close` → (성공+성공) 또는 (`close` 성공+`answer` `Conflict`) 만·최종 `closed`) / 익명 접수 한 건 → DB 열에 `enc1:` 암호문(이름·이메일·전화·연락처 원문·본문 원문이 어느 열에도 없음) → 관리 목록에 마스킹 값(본문 포함) / 이름·이메일·전화·연락처 원문·본문으로 검색·필터·정렬하면 400(본문 `q` 도) / `inquiry.read_contact` 없으면 그 필드가 출력·검색·필터에서 빠짐·`inquiry.read` 도 없으면 403 / 입력 오류(이름 없음·연락처 둘 다 없음·모르는 `kind`·본문 길이) `Rejected` / 같은 IP 가 한도(기본 15분 5회)를 넘기면 429 + `Retry-After`·다른 IP 는 영향 없음·창이 지나면 다시 허용(`FixedClock`)·`SubmitAttempt`·로그에 원본 IP 없음(접수 감사의 IP 는 `IP_STORAGE` 를 따름)·바깥 `atomic` 안 `submit` 은 `KitConfigError`·`atomic` 밖에서는 롤백돼도 시도가 남음·신뢰 프록시 밖 `X-Forwarded-For` 위조로 우회 못 함·`TRUSTED_PROXIES` 안이면 그 값으로 셈·입력 오류로 롤백돼도 시도는 셈·동시 경합에서 한도 초과 없음(PG·MySQL) / honeypot 채움 → 저장 0·사건 0·알림 0·응답은 정상과 같고 횟수엔 셈 / `submit` 직접 호출도 같은 한도(`ip` 필수) / 접수 알림 fake 채널 1건 — 제목·본문·`vars` 어디에도 이름·연락처·본문 조각 없음·알림 어댑터가 실패해도 접수는 성공이고 구독 행이 재시도 / 사건 재전달에도 알림 1건 / `answer` → `answered`·시각·처리자, `reply` → fake 메일 1통·같은 키 재요청도 1통(응답 유실 뒤 재호출이 이미 `answered` 여도 앞 결과)·서로 다른 문의에 같은 외부 키 → 각자 1통·`related`·본문이 어긋난 같은 키 `Conflict`·이메일 없는 문의 `Rejected`·`closed` 문의 `Conflict`·영구 실패한 메일은 `reply_status` 로 보이고 새 키로 재전송·`unknown` 은 `NeedsHuman`·`reply` 대 `close`·다른 키 `reply` 대 `reply`·동시 재전송에서 패자의 메일이 커밋되지 않음·notify 없으면 501 / 복호 실패 — 운영 묶음에서 키를 빼도 목록이 500 없이 나머지 필드·행이 보이고 표지, 그 행을 `answer` 로 저장해도 암호문 그대로, 복구 키를 적재하면 다시 읽힘, 키 없는 상태의 `dumpdata` → `loaddata` → 키 복구 뒤 원문 복호 왕복, 표지가 마스킹·내보내기·알림·`reveal` 로 흘러가지 않음(`reveal` 은 `NeedsHuman`), 기본 `raise` 열은 그대로 `DecryptionFailed` / 입구마다(위 표) 열람 기록이 한 줄씩 — admin 목록·상세·액션·HTTP 목록·상세·처리·MCP 도구·`reveal`·`import`, 스코프 없는 staff 의 admin 거부 / 보관 기간(1년) 지난 문의만 파기·딸린 notify 메시지까지 파기·앱이 `subject_links` 로 더한 사본(예제의 `AiRun`·`Proposal`)까지 파기·감사와 접속기록에 개인정보 없음 / `import_record` 재실행 → 같은 행 건너뜀·사건 0·시각·상태 보존·`inquiry.import` 없으면 403·값·시각·상태 결속이 어긋난 행은 `Rejected`(보정 없음) / 교차 테넌트 접근 거부(`NotFound`)·목록에 다른 테넌트 0건. 모두 fake 어댑터로 외부 계정 없이, 시험 하나 CPU 1.0초 안에서.
**범위 밖**: 첨부 파일, 스레드(주고받는) 대화, SLA·응답 시한, 담당자 배정, AI 분류·AI 초안·승인 답장(예제 앱에 남는다), 다국어, SMS·알림톡 답장, 문의 엑셀 내보내기(앱이 `SheetSpec` 을 만들면 M13 내보내기 규칙 — 마스킹·사유·접속기록 `export` — 이 그대로 걸린다), 다른 사이트로 넘기는 전달 대기열·서버 간 공유 비밀 입구(앱 어댑터), 회원이 자기 문의를 다시 보는 화면, 일반 rate limit 도구(M0.2).

### M17 사용량·한도

**목적**: LLM·바깥 API 호출의 사용량(요청·토큰·비용)을 테넌트·주체·용도·모델별 일(KST) 버킷에 원자적으로 더하고, 규칙(범위·측정값·창)으로 한도를 걸어 넘으면 429 + `Retry-After` 로 막는다. kit ai 의 월 예산(`AiBudget`)을 이 모듈로 합치고, kit 밖 LLM 호출도 `record(...)` 하나로 같은 표에 쌓는다. 첫 적용 앱은 앱 A(아래 「앱 이전 길」)다. 표기: 아래 첫 행의 **대표 결정** 둘은 그대로이고, `*(대장 추정)*` 은 대장 지시서의 추정, `*(작업자 추정)*` 은 이 설계가 가장 작은 안으로 정한 것이다(PR 「열린 질문」과 같은 목록).

| 규약 | 내용 |
|---|---|
| 대표 결정 | ① 비용은 달러(USD)로 저장하고 원화는 표시 때만 환산한다 — 저장·한도 판정·집계는 모두 USD, 표시용 `DISPLAY_KRW_PER_USD`(설정 한 값, 없으면 원화 칸을 내지 않는다)로 곱해 `*_krw` 를 응답에 더할 뿐이다. 실시간 환율 조회는 없다. ② kit ai 의 월 예산(`AiBudget`·`MONTHLY_LIMIT_KRW`)은 M17 로 합친다 — ai 가 M17 의 `reserve`/`settle` 을 부르고, 기존 ai 데이터는 이전 마이그레이션으로 KRW → USD 로 옮긴다(M5 「M17 합침」). |
| 모델 | 모두 `TenantScoped`(교차 테넌트 FK 금지·`tools/check_tenancy.py` 통과, 부분 유일 인덱스 없음). `UsageBucket`(일 집계), `UsageCounter`(한도가 읽는 카운터), `UsageLimit`(테넌트별 한도 값), `UsageReservation`(예약), 그리고 ai 데이터 이전 때만 쓰는 상태 행 `UsageMigration`(M5 「M17 합침」). 단가표는 모델이 아니라 설정이다. |
| 차원·일 버킷 *(대장 추정)* | 테넌트가 1급이고 주체(`subject`)·용도(`call_type`)·모델(`model`)이 차원이다. `UsageBucket(tenant, date, subject, call_type, model, requests, input_tokens, output_tokens, cached_tokens, cost_usd, estimated_cost_usd, unpriced_requests, source, complete)` — `(tenant, date, subject, call_type, model)` 유일. **일 버킷은 보고용이다 — 한도의 정본은 아래 카운터이고 버킷에서 카운터를 다시 만들지 않는다.** `source` ∈ `record`(기본)·`import`(앱이 `import_buckets` 로 옮긴 옛 행), `complete` 는 요청·토큰 열이 다 있던 행이면 참(비용만 있던 옛 행은 거짓 — 토큰 0 은 「모름」이다). `date` 는 `USAGE["TZ"]`(기본 `Asia/Seoul`)의 날짜, 시각은 코어 `Clock`(M0)만 쓴다. `subject` 는 `kind:id` 문자열이고 `""` 은 「주체 없음」 — 방문자·IP처럼 개수가 큰 값은 버킷 차원에 넣지 않고 한도 키(`limit_keys`)로만 쓴다. `model` 은 `provider:model`(제공자를 아는 입구) 또는 호출자가 준 이름 그대로다. `cost_usd` 는 토큰 × 단가로 계산한 값, `estimated_cost_usd` 는 정산이 끝내 오지 않아 예약액으로 확정한 값(아래 「예약이 남는 경우」)이라 둘을 따로 둔다 — 다시 계산은 앞의 것만 건드린다. 비용 합은 `Decimal(18, 6)`. |
| 더하기(원자) *(대장 추정 — 길은 작업자 추정)* | 읽고 더하고 쓰지 않는다. ① `UPDATE bucket SET requests = requests + :n, …, cost_usd = cost_usd + :c WHERE <키>` — 영향 1행이면 끝. ② 0행이면 행이 없는 것이므로 세이브포인트 안에서 `INSERT`(첫 값). ③ 유일 제약 위반(동시에 다른 호출이 먼저 만듦)이면 세이브포인트만 롤백하고 ① 을 한 번 더 한다. DB 안의 식이라 PostgreSQL·MySQL·SQLite 어디서든 동시 호출의 합이 맞고, `ON CONFLICT`·`ON DUPLICATE KEY` 문법에 기대지 않아 DB 별 갈림이 없다(M0.2 ④ 의 `bulk_create(update_conflicts)` 는 값을 `F` 식으로 더하지 못해 쓰지 않는다). **교착·잠금 시간 초과(MySQL 1213·1205)는 모듈 안에서 다시 시도하지 않는다** — `Transient`(503)로 올린다. 교착으로 롤백된 트랜잭션은 통째로 다시 해야 하고 그 재시작은 최상위 트랜잭션을 연 쪽의 일이다(MySQL 문서의 교착 처리 권고와 같다 — 바깥 `atomic` 안에서 이 모듈만 다시 하면 바깥의 앞선 쓰기는 이미 롤백돼 있다). 요청 핸들러·워커·호출자가 `Transient` 를 받아 전체를 다시 한다. 바깥 `atomic` 은 `record`·`settle`·`release` 에 허용되고(바깥이 롤백되면 이 쓰기도 함께 롤백 — 호출자가 고른 결과), `reserve` 만 금지다(아래 「예약이 남는 경우」). 경합 시험은 PostgreSQL·MySQL 에서 돈다(SQLite 는 순차 시험만). |
| 단가표·미등록 모델 *(대장 추정)* | 단가표는 하나 — `USAGE["PRICES"] = {"<provider>:<model>": {"input", "output", "cached"}}`(USD / 100만 토큰, `cached` 없으면 `input`, 지금 ai 단가표와 같은 꼴·같은 뜻). ai 의 `AI["PRICES"]` 는 이 표로 옮겨 가고 두 곳에 두지 않는다. 조회는 `provider:model` → `model` 순서. 호출 하나의 비용은 `(input × p_in + output × p_out + cached × p_cached) / 10⁶` 를 **소수 6자리로 올림**(지금 ai 의 올림 규칙 그대로)이고, 세 토큰 칸은 서로 겹치지 않는다. **모르는 모델은 비용 0 이 아니라 `None`** 이다: `price()` 가 `None`, `record` 는 토큰·요청 수는 더하되 비용은 더하지 않고 `unpriced_requests` 를 올린다(집계 응답에도 `unpriced_requests` 가 그대로 나간다). 비용 hard 규칙이 걸리는 호출을 단가 없는 모델로 `reserve` 하려 하면 상한을 모르므로 **거절한다 — 설정 오류**(`UnpricedModel`, `KitConfigError` 하위: HTTP 500 `internal_error` + 운영 알림이고 한도 없이 통과시키지 않는다). ai 는 지금처럼 단가 없는 경로를 `AiNotConfigured`(`NeedsHuman`)로 먼저 거른다. 단가 없는 모델의 `record` 는 비용 카운터에도 쌓지 못하므로(비용 0 이 아니라 모름) 비용 hard 규칙의 보장 밖이다(아래 「기록 `record`」). |
| 한도 규칙 *(대장 추정)* | 규칙 = **(범위, 측정값, 창)** + 모드. 선언: `{"key": "chat.visitor.minute", "scope": "key:visitor", "measure": "requests", "window": "minute", "entry": "http", "limit": 20, "mode": "hard", "call_types": ["chat"], "models": None}`. `key` 는 `<영역>.<이름>…` 소문자·유일. 범위 `scope` ∈ `tenant`·`subject`·`call_type`·`model`·`key:<이름>`(`limit_keys` 의 키 — IP·방문자 따위, **요청 수 규칙에만**, 키는 HTTP 입구만 받으므로 `entry=http` 규칙에만. `model` 범위는 HTTP 입구가 모델을 몰라 `entry=call` 규칙에만). 측정값 `measure` ∈ `requests`·`tokens`(= input + output + cached)·`cost_usd`. 창 `window` ∈ `minute`·`day`·`month`·`total`(누적). 모드 `mode` ∈ `hard`(넘으면 막음)·`soft`(막지 않고 경보만). `call_types`·`models` 는 이 규칙이 세는 호출을 좁히는 글롭(`ai.*` 꼴, 생략하면 전부). **요청 수 규칙은 소비 입구 `entry` ∈ `http`·`call` 을 하나 갖는다**(생략하면 `call`): `http` 규칙은 HTTP 미들웨어·`@usage_limited` 만 소비하고, `call` 규칙은 `reserve`·`record`(ai 호출 포함)만 소비한다 — 한 규칙은 한 입구에서만 세어진다. 그래서 한 HTTP 요청 안의 LLM 호출 둘은 `call` 규칙을 2 소비하고 `http` 규칙은 1 소비한다. 토큰·비용 규칙은 `entry` 없이 `reserve`·`record` 입구만 지난다. **분 창은 요청 수만** 허용한다(토큰·비용은 호출이 끝나야 알 수 있어 분 단위로 막을 수 없다 — 선언 검사가 거부, 열린 질문). 창은 고정 창이다: 분 = 에포크 분, 일·월 = `USAGE["TZ"]` 달력, 누적 = 끝없음(슬라이딩 창은 범위 밖). 규칙은 코드(Registry `USAGE_RULES`, 앱의 `usage.py`)와 설정(`USAGE["RULES"]` — 새 규칙 또는 같은 `key` 의 값 덮어쓰기)에서 오고 겹친 `key` 는 설정이 이긴다. 검사는 시작 점검 `kit_usage.E001`(측정값·창·범위 조합, `entry` 는 요청 수 규칙에만·값은 `http`·`call`, 키 겹침, 글롭 형식). |
| 테넌트별 값 *(대장 추정)* | 규칙의 모양(범위·측정값·창)은 배포 선언이고, **값**(`limit`·`mode`·`enabled`)은 테넌트마다 바꾼다: `UsageLimit(tenant, rule_key, limit, mode, enabled, version)` — `(tenant, rule_key)` 유일. 읽기 순서는 테넌트 행 → 설정 덮어쓰기 → 코드 기본값(M0.2 ④ 와 같은 꼴, 한도는 호출마다 읽어서 쓰므로 바꾸면 곧바로 적용). 쓰기는 `set_limit(principal, rule_key, *, limit, mode, enabled, reason)` 하나 — 스코프 `usage.manage` 를 가진 사람(세션·OAuth)만, AI·MCP·작업 주체는 `NotPermitted`, 관리 명령 `kit_usage limit set` 은 `system`. 한 트랜잭션에서 행 잠금 → `version+1` → 감사 `audit.record_change`(한 행, 실패하면 값도 롤백) → 신호 `usage.limit.changed`. 규칙 `key` 가 없으면 `Rejected`(`unknown_rule`), 음수·0 미만이면 `Rejected`(`invalid_args`). |
| 카운터와 넘침 없음 *(대장 추정)* | 한도를 읽는 쪽은 버킷이 아니라 `UsageCounter(tenant, rule_key, scope_key, window_key, used, reserved, window_end, warned_at)` 다(`(tenant, rule_key, scope_key, window_key)` 유일 — `scope_key` 는 범위의 값, `window_key` 는 `m<에포크 분>`·`YYYY-MM-DD`·`YYYY-MM`·`-`). `used`·`reserved` 는 정수(BigInteger)다 — 요청 수·토큰은 그대로, 비용은 micro-USD(10⁻⁶ USD, 일 버킷 `cost_usd` 의 소수 6자리와 같은 눈금)로 저장해 조건부 UPDATE 의 비교가 정확하다. 행은 처음 쓸 때 세이브포인트 안 `INSERT` 로 보장한다(유일 위반이면 있는 것으로 보고 넘어감 — 지금 ai `_ensure_budget` 과 같은 꼴). **예약은 조건부 UPDATE** 한 문장이다: `UPDATE counter SET reserved = reserved + :a WHERE id = :id AND used + reserved + :a <= :limit`(hard). 영향 0행 = 한도 초과. 행 잠금이 같은 카운터의 동시 예약을 한 줄로 세우므로 **동시 예약 둘의 합이 한도를 넘을 수 없다** — PostgreSQL·MySQL·SQLite 모두에서 성립하고 `RETURNING`·`FOR UPDATE` 읽기가 필요 없다. 한 호출에 맞는 카운터가 여럿이면(방문자·테넌트·IP·월 비용 …) **한 `atomic` 안에서 `(rule_key, scope_key, window_key)` 순서로** 올리고 하나라도 0행이면 예외로 통째로 롤백한다(앞서 올린 것이 모두 되돌아가고, 거절된 시도는 한도를 쓰지 않는다 — 교착도 순서로 줄인다). 합이 한도를 넘을 수 있는 경우는 둘뿐이다: `record`(이미 쓴 것을 센다 — 막지 못함)와 예약액을 넘긴 정산(`settle` 이 상한 계약을 어긴 호출). **카운터가 한도의 정본이고 일 버킷은 보고용이다.** 한도 판정은 카운터만 보고, 버킷에서 카운터를 다시 만드는 명령·규약은 없다(예약 상한 확정·`key:` 범위 때문에 둘의 합은 다를 수 있다 — 어긋나도 한도는 카운터가 정한다). 창이 끝난 카운터는 `kit_usage prune` 이 지운다(누적 창은 지우지 않는다). |
| 예약·정산(비용 한도 일반화) *(대장 추정)* | ai 의 「예약 → 정산」 을 측정값 셋으로 넓힌 것이다. `reserve(principal, *, call_type, model, amounts, subject=None, limit_keys=None, ttl=15분) -> Reservation` — `amounts = Amounts(requests=1, tokens=0, cost_usd=0)` 는 **상한**(비용은 입력 추정 × 입력 단가 + `max_tokens` × 출력 단가, 지금 ai 계산 그대로). 맞는 카운터마다 위 조건부 UPDATE 로 `reserved` 를 올리고, `UsageReservation(tenant, id, status, call_type, model, subject, amounts, bucket_date, holds, expires_at)` 에 요청받은 원래 상한(`amounts` — 요청 수·토큰·최대 비용)과 버킷 귀속(`bucket_date`·`call_type`·`model`·`subject`)을 `holds`(어느 카운터에 얼마를 잡았는지)와 따로 같은 트랜잭션에서 남긴다 — 맞는 규칙이 하나도 없어 `holds` 가 비어도 예약 행은 만든다. `settle(reservation, usage, *, charge_reserved=False) -> bool` — 잡은 만큼 `reserved` 를 빼고 실제 값을 `used` 에 더하고(조건 없음: 이미 쓴 것) 버킷에 더한다. `charge_reserved=True` 는 응답을 잃어 실제 값을 모를 때 예약액으로 확정한다 — 카운터는 `holds` 만큼, 버킷은 `amounts`·`bucket_date` 대로 요청 수와 `estimated_cost_usd` 를 올린다(토큰은 상한 추정이라 버킷 토큰에 더하지 않는다). `release(reservation) -> bool` 은 아무것도 쓰지 않았을 때 전액 돌려준다(버킷에 안 씀). 셋 다 한 `atomic` 안에서 **예약 행을 먼저 조건부로 전이**(`open → settled·released·expired`, M0.2 ② `StateMachine` — 다섯째 표)한 뒤 카운터·버킷을 쓰므로 같은 예약을 두 번 정산해도 둘째는 0행·`False` 이고 아무것도 바뀌지 않는다. 상태: `open`(OPEN)·`settled`·`released`(DONE)·`expired`(FAILED). `check(principal, …)` 는 같은 규칙을 읽기만 하고(소비 없음) 넘으면 같은 오류를 낸다. |
| 예약이 남는 경우 *(작업자 추정)* | 아래 표. 만료 기본 15분(지금 ai `STALE_AFTER` 와 같다)은 `reserve(ttl=)` 로 호출마다 바꾼다. |
| 기록 `record` *(대장 추정)* | 공개 진입점. `record(principal, *, call_type, model, provider=None, usage=Usage(input, output, cached), subject=None, limit_keys=None, at=None) -> Recorded(cost_usd: Decimal \| None, unpriced: bool)` — 이미 일어난 호출을 센다: 일 버킷에 더하고, 맞는 카운터의 `used` 를 **조건 없이** 올린다(한도를 못 막는다 — 막는 것은 호출 앞 `check`·`reserve`·데코레이터). **`record` 는 관측 전용이다**: 비용·토큰 hard 한도는 호출 앞 `reserve` → 뒤 `settle`/`release` 로만 지킨다. 비용 hard 규칙이 걸린 범위에서 `reserve` 없이 `record` 만 쓰는 호출은 한도 보장 밖이다 — 카운터에 쌓여 다음 `reserve` 를 줄일 뿐 그 호출 자체는 막히지 않고, 단가 없는 모델은 비용 카운터에도 쌓이지 못한다. soft 규칙을 넘기면 경보(아래). kit 밖 LLM 호출(langchain 콜백 등)은 응답 뒤 이 함수 하나만 부르면 된다. 같은 호출을 두 번 `record` 하면 두 번 더해진다 — 중복 제거 키는 두지 않는다(호출자 책임, ai 는 `settle` 이 조건부라 한 번뿐 — 다음 판 후보). **요청 수는 규칙의 `entry` 로 소비 입구가 갈린다**: `record`·`reserve` 는 `entry=call` 규칙의 요청 수만 올리고 `entry=http` 규칙은 건드리지 않는다(그것은 HTTP 입구의 몫). 요청 문맥에 남기는 표시는 없다 — 그래서 http 규칙이 센 한 HTTP 요청 안에서 ai 호출 두 번 → `call` 규칙(`ai.*`) 2 소비·`http` 규칙(`chat.*`) 1 소비다. 요청 문맥이 없는 워커·관리 명령도 같다(`call` 규칙만 센다). |
| 경보(soft) *(대장 추정)* | soft 규칙이 한도를 넘는 순간 `UPDATE counter SET warned_at = :now WHERE id = :id AND warned_at IS NULL AND used + reserved > :limit` 이 1행이면 신호 `usage.limit.warned`(+ 운영 로그 `sandcorp_kit.ops`, M0.2 ④ 의 운영 알림 길)를 **창마다 한 번** 낸다. 알림 채널을 새로 만들지 않는다 — 받아서 보내는 것은 M6 구독·M5 규칙이 한다. |
| 입구 | 한도가 걸리는 입구는 아래 표 하나다. 새 입구를 더하려면 표와 시험(`tests/usage/test_entrances.py`)에 먼저 더한다. 입구마다 성공·초과 시험이 있고, 「kit 안에서 LLM 제공자 `complete` 를 부르는 곳은 `ai/service.py` 한 곳」을 AST 시험이 지킨다(규칙이 한 입구에만 걸리는 꼴 방지). |
| 오류 | M0.2 ① 갈래: `UsageLimitExceeded(Rejected)` — `code="usage_limit_exceeded"` 429, `headers()` 가 `Retry-After`(창이 끝날 때까지 올림 초, 최소 1; 누적 창은 없음). 같은 입력을 지금 다시 보내면 같은 결과(창이 끝나야 달라진다)라 `Rejected` 이고 워커는 재시도로 바꾸지 않는다(`AiBudgetExceeded` 와 같은 갈래 — 규칙 실행은 건너뜀). `extra` 는 `rule`·`window` 뿐이다(한도 값·사용량은 응답에 내지 않고 `GET limits` 가 권한 있는 사람에게만 보인다). `AiBudgetExceeded` 는 이 클래스의 하위(`code="ai_budget_exceeded"` 유지 — 호환 벡터). 단가 없는 모델의 hard 비용 `reserve` 는 설정 오류 `UnpricedModel`(위 「단가표」), 맞는 `limit_keys` 가 빠진 hard 규칙은 `Rejected`(`limit_key_missing` — 빠뜨려서 한도를 우회하지 못하게 닫힌 쪽으로, soft 는 건너뛰고 운영 로그). 일시 오류는 `Transient`: 교착·잠금 시간 초과(위 「더하기」), 그리고 캐시 길 hard 규칙의 캐시 오류는 `UsageUnavailable`(`code="usage_unavailable"` 503, `Retry-After: 1` 고정 — 닫힌 쪽으로 거절, 아래 「고빈도 요청 제한 길」). 오류 계약표(M0.2 ①)에 위 행을 입구마다 더한다. |
| HTTP | `GET /kit/usage/summary?filter[date__gte]=&group_by=date,call_type,model,subject`(`usage.read`, 목록 규약 K03 `ListSpec` — 합계·`unpriced_requests`·`incomplete`(가져온 불완전 행이 합에 들어 있으면 참)·표시 환산 `*_krw`), `GET /kit/usage/limits`(`usage.read` — 효과 규칙·값·출처 tenant·default·테넌트 범위 카운터의 `used`·`reserved`·`window_end`), `PUT /kit/usage/limits/{rule_key} {limit, mode, enabled, reason}`(`usage.manage`), `GET /kit/usage/metrics`(`usage.metrics`, 읽는 어댑터가 있을 때만 — 없으면 501 `feature_unavailable`). 기존 `GET /kit/ai/budget` 은 이 카운터를 읽고 같은 경로·`*_krw` 이름을 유지한다(M5). 화면은 없다(M8 이 나중에). |
| 이벤트 | `usage.limit.warned`, `usage.limit.changed`, `usage.reservation.expired`(동기 신호 — 같은 트랜잭션, ai 가 받아 `AiRun` 을 닫는다). `spec/events.md` 에 더한다. |
| 정리 | `kit_usage prune`(창이 끝난 지 2일 넘은 카운터 중 `reserved = 0` 인 것 삭제 — 버킷은 지우지 않는다)·`kit_usage expire`(만료 예약 확정)·주기 작업 `usage.expire`·`usage.prune`(`kit_jobs` 가 있으면 자동 등록, `scope="tenant"`). jobs 가 없으면 점검 경고와 함께 관리 명령을 바깥 cron 으로 돌린다. |
| 단가·다시 계산 명령 *(대장 추정)* | `kit_usage prices-diff [--source litellm] [--tolerance 1%] [--check]` — LiteLLM 가격 목록과 우리 단가표를 **대조만** 한다(표를 고치지 않는다): 우리 표에 없는 모델(우리 표·최근 30일 버킷에 나온 것만), 단가가 다른 모델, 우리만 있는 모델을 찍고 `--check` 면 차이가 있을 때 종료 코드 1. `kit_usage recompute --from D --to D [--tenant T] [--apply]` — 기본은 **dry-run**(바뀔 버킷·비용 차이를 찍기만 함). `--apply` 는 날짜 구간의 `cost_usd`·`unpriced_requests` 를 지금 단가표로 다시 계산한다(`estimated_cost_usd`·토큰·요청 수는 그대로, 버킷 합계로 한 번 올림 — 호출별 올림의 합과 호출 수 × 10⁻⁶ USD 이내로 다르다). 버킷마다 `UPDATE … WHERE cost_usd = :읽은 값` 으로 쓰고(읽은 뒤 `record` 가 더한 값은 덮지 않으며 0행이면 건너뛰고 보고 — 다시 돌리면 된다) **카운터는 건드리지 않는다**(버킷은 보고용 — 한도는 그때 센 값 그대로). `source="import"` 버킷은 건너뛰고 건너뛴 수를 보고한다(토큰 열이 없던 옛 행은 단가로 다시 셀 수 없다). 다시 계산은 한도를 호출하지 않는다. |
| Slot·어댑터 *(대장 추정 — 자리 모양은 작업자 추정)* | 외부 효과만 Slot(M0.1)이고 모든 Slot 에 fake 가 있다. `usage.price_source`(keyed·`required=False`, 어댑터 `litellm`·`fake`, `LlmPriceSource.fetch() -> dict[str, Price]` — HTTP 는 M0.2 ③ `configured` 전송기, 주소는 계정 옵션 `URL`(운영자가 넣는다, 코드에 고정하지 않음)). `usage.exporter`(keyed·`required=False`, 어댑터 `langfuse`·`prometheus`·`fake`, 능력 `push`·`pull`) — `langfuse` 는 `push`: 기록·정산이 Outbox 행(topic `usage.export`)을 같은 트랜잭션에 쓰고 워커가 보낸다(바깥 실패가 기록·한도를 막지 않는다), `prometheus` 는 `pull`: `GET /kit/usage/metrics` 가 버킷 합계(`kit_usage_requests_total{tenant,call_type,model}` 따위 — 주체·날짜는 라벨에 넣지 않는다)를 노출 형식으로 렌더하고 프로세스 안 카운터에 기대지 않는다(여러 프로세스에서도 맞다). 두 Slot 이 비어도 모듈은 뜬다(빈 자리는 오류가 아니다). 어댑터 의존(`httpx`)은 extras `[usage]` 에 두고 어댑터 모듈 안에서만 import 한다. **고빈도 요청 제한용 Redis 는 Slot 이 아니다** — 외부 효과가 아니라 키트 상태이므로 M0.2 ⑦ 의 `KitCache` 포트를 쓴다(아래). |
| 고빈도 요청 제한 길 *(대장 추정)* | 기본은 DB 카운터(위)다. `USAGE["REQUESTS_BACKEND"] = "cache"` 로 두면 **분 창 · 요청 수 규칙만** `KitCache.incr(key, ttl)`(고정 창 원자 증가, 키가 새로 생길 때만 TTL — 창 길이 + 여유)로 센다: 키 = `usage:<테넌트>:<rule_key>:<scope_key>:<창 키>`, `incr` 결과가 한도를 넘으면 초과. 규약: ① 캐시 길은 거절된 시도도 센다(고정 창 카운터의 성질 — DB 길은 롤백으로 세지 않음) ② 한 호출에 DB 카운터와 캐시 카운터가 섞이면 DB 쪽을 먼저 올리고 캐시를 같은 `atomic` 의 마지막에 올린다(캐시가 넘으면 DB 쪽은 롤백, 앞서 통과한 캐시 키는 이미 올라가 있음) ③ **캐시 오류 때 DB 로 대신 세지 않는다**(정본이 둘이 되는 것을 막는다): hard 규칙은 닫힌 쪽으로 실패 — 그 호출을 `UsageUnavailable`(503 `usage_unavailable`, `Retry-After: 1`)로 거절하고 이미 올린 DB 쪽은 롤백하며 운영 로그를 남긴다. soft 규칙은 캐시 오류에도 통과한다(경보만 건너뜀) ④ **soft 는 캐시 길에서도 늘 통과**한다(429 없음): 넘으면 경보 신호 `usage.limit.warned` 를 창마다 한 번만 내고, 그 한 번은 `KitCache.add("usage:warned:<위 키>", "1", ttl)` 이 참일 때 얻는다. 공유 백엔드가 아니면 쓸 수 없다: 상태 백엔드가 `redis` 가 아니면 시작 점검 `kit_usage.E002`(프로세스 안 `memory` 는 `DEBUG` 에서만). 일·월·누적 창과 토큰·비용 규칙은 언제나 DB 다. |
| 권한 | 스코프 `usage.read`·`usage.manage`·`usage.metrics`(M1 등록). 함수 첫 인자는 `Principal`. `reserve`·`settle`·`record` 는 어떤 주체(`user`·`client`·`ai`·`system`·`job`)로도 부를 수 있다 — 한도는 호출자 권한이 아니라 규칙이 정한다. 값 쓰기(`set_limit`)는 위 「테넌트별 값」. |
| 경계 — 로그인 제한과 합치지 않는다 | auth(M2)의 로그인 실패 잠금(DB 카운터·`SELECT … FOR UPDATE`·backoff)은 계정 하나의 비밀번호 추측 방어이고 행 갱신과 한 트랜잭션이라 M17 과 합치지 않는다(M0.2 ⑦ 「범위 밖」 과 같은 줄). D7 이 코어에서 뺀 rate limit 은 코어 밖인 이 모듈이 맡는다 — 코어에 넣지 않는다는 결정은 그대로다. |

**입구** — 한도 규칙이 걸리는 입구. 규칙마다 걸리는 입구가 갈린다: `entry=http` 요청 수 규칙은 앞 두 입구(HTTP 미들웨어·데코레이터)만, `entry=call` 요청 수 규칙과 토큰·비용 규칙은 나머지 입구(`reserve`·`record`·`check`)만 지난다.

| 입구 | 어디서 | 걸리는 측정값 | 방식 | 초과 시 |
|---|---|---|---|---|
| HTTP 미들웨어 `UsageGuardMiddleware` | 경로 접두어 → `call_type` 표(`USAGE["HTTP"]["ROUTES"]`, 항목마다 `keys`: `ip`·`user`·`header:<이름>`), 테넌트·인증 미들웨어 뒤. IP 는 감사 모듈의 신뢰 프록시 규칙(M4 `TRUSTED_PROXIES`)으로만 얻고 날 `X-Forwarded-For` 를 읽지 않는다 | `requests`(`entry=http` 규칙) | 맞는 카운터를 한 `atomic`(또는 캐시 길)에서 올림 — `entry=http` 규칙만 소비하고 그 규칙은 다른 입구에서 다시 세지 않는다 | 429 `usage_limit_exceeded` + `Retry-After`(오류 형식 M0). 캐시 길 hard 규칙의 캐시 오류는 503 `usage_unavailable` + `Retry-After: 1` |
| 뷰 데코레이터 `@usage_limited(call_type, subject=, keys=)` | ninja 뷰·MCP 도구(M3 — `isError` 오류 `usage_limit_exceeded`) | `requests` | 위와 같음(경로 표에 없는 뷰·도구용) | 같음 |
| ai 호출 `ai.service.run` | 제공자 `complete` 앞 | `requests`·`tokens`·`cost_usd` | `reserve` → 호출 → `settle`/`release`(대체 모델은 새 예약) | `AiRun` `budget_exceeded` 행 + `AiBudgetExceeded`(규칙 실행은 건너뜀) |
| `usage.reserve` 직접 | kit 밖 LLM 호출 앞 | 전부 | 위 「예약·정산」 | `UsageLimitExceeded` |
| `usage.check` 직접 | 비싼 준비 작업 앞 빠른 거절 | 전부(`entry=call`·토큰·비용 규칙) | 읽기만(소비 없음) — 확정은 뒤의 `reserve`·`record` | `UsageLimitExceeded` |
| `usage.record` 직접 | 응답 뒤(langchain 콜백 등) | 전부 | 버킷 + 카운터 조건 없이 더함 | 막지 않음 — 관측 전용(soft·hard 모두 카운터에 반영, soft 는 경보). 비용 hard 규칙의 보장은 `reserve` 입구에만 있다 |
| 관리 명령·주기 작업 | `kit_usage prune`·`expire`·`recompute`·`limit set`, `usage.expire`·`usage.prune` | 해당 없음 | 한도를 거치지 않고 카운터·버킷·값만 쓴다(`expire` 는 예약액 확정 — 만료 때 한도 검사 없음) | — |
| 값 쓰기 `set_limit` | `PUT /kit/usage/limits/{key}`·`kit_usage limit set` | 해당 없음 | 「테넌트별 값」 행렬 | `NotPermitted`·`Rejected` |

**예약이 남는 경우** — 정산이 안 오거나 응답을 잃어 예약이 열린 채 남는 경우와 그 끝.

| 경우 | 남는 것 | 정리 |
|---|---|---|
| 호출 중 프로세스가 죽거나 `settle` 을 못 부름 | `open` 예약 + 카운터 `reserved` | `expires_at`(기본 15분)이 지나면 `expire` 가 예약액으로 확정 — 카운터 `used += holds`, 버킷에는 예약 행의 `amounts`·`bucket_date`·`call_type`·`model`·`subject` 대로 요청 수·`estimated_cost_usd` 를 더함(토큰은 상한 추정이라 더하지 않는다 — 카운터가 정본이고 버킷은 보고용이라 합이 다를 수 있다. 규칙이 없어 `holds` 가 비어도 같다), 신호 `usage.reservation.expired`(ai 가 받아 `AiRun` 을 `error`(`unsettled: 예약 시한 초과`)로 닫음 — 예약 행 → `AiRun` 순서로 잠가 정산과 교착하지 않음), 운영 로그 |
| 응답을 잃음(`effect=possible`, M0.2 ③ — C10) | 같음 | ai 가 곧바로 `settle(charge_reserved=True)` — 만료를 기다리지 않고 예약액으로 확정 |
| 요청이 나가지 않음(`effect=none`) | 같음 | `release` — 전액 돌려주고 버킷은 안 씀(대체 모델이면 새 예약) |
| 늦은·중복 `settle`·`release` | 이미 끝난 예약 | 조건부 전이 0행 → `False`, 아무것도 안 바뀜(만료가 먼저면 만료가 이긴다 — 지금 ai 와 같다) |
| 호출자의 바깥 트랜잭션이 롤백 | 호출은 나갔는데 예약이 없음 | `reserve` 를 바깥 `atomic` 안에서 부르면 `KitConfigError`(시험 설정 `TESTING` 은 제외 — `record`·`settle`·`release` 는 허용, 바깥이 롤백되면 같이 롤백) — 호출 앞 예약은 자기 트랜잭션으로 커밋한다. ai 가 그런 자리에서 부르는지는 U05 가 확인한다 |
| 카운터 `reserved` 와 열린 예약의 합이 어긋남(버그·수동 수정) | 카운터 | `kit_usage expire` 끝에 대조해 어긋나면 운영 알림만 낸다(자동으로 고치지 않음 — 카운터를 고치는 도구는 다음 판 후보) |

**Django**: `kit_usage`(다른 앱 `kit_<모듈>` 꼴 — 앱 이름은 작업자 추정, 모듈 `sandcorp_kit.usage`). 확장 지점 — 규칙 선언(Registry `USAGE_RULES`), 단가 원천(Slot `usage.price_source`), 내보내기(Slot `usage.exporter`), 요청 한도 길(상태 포트 `KitCache`). 레포지토리 계층은 두지 않는다(「넣지 않는 것: Repository 계층」을 따른다) — 서비스 함수(`record`·`reserve`·`settle`·`release`·`check`·`set_limit`·`import_buckets`)와 모델 매니저를 쓴다. 설정: `SANDCORP_KIT["USAGE"] = {"TZ", "PRICES", "RULES", "REQUESTS_BACKEND", "HTTP", "DISPLAY_KRW_PER_USD", "MIGRATE_KRW_PER_USD"}`. 시스템 점검: `kit_usage.E001`(규칙 선언)·`E002`(캐시 길에 공유 백엔드 없음)·`E003`(`USAGE["TZ"]` 가 옛 `AI["BUDGET_TZ"]` 와 다름 — 이전 때 달 경계가 어긋남).
**Spring**: 이번 판에 없다. Spring 은 다음(같은 규약·벡터로 `kit-usage` 를 만드는 것은 별도 판).
**시험 기준**(위치 `django/tests/usage/`, ai 쪽 고침의 시험은 기존 `django/tests/ai/`): 창 벡터(분·일·월·누적 키, KST 자정·월말 경계, `Retry-After` 초) / `record` 하나 → 일 버킷에 더함·같은 키 동시 20회 → 합 20(PG·MySQL, SQLite 는 순차) / 한도 하나 넘으면 429 + `Retry-After`, 다른 테넌트 영향 없음 / 모르는 모델 → 비용 0 아님·`unpriced_requests`·집계에 그대로, 비용 hard 규칙 범위에서 단가 없는 모델 `reserve` → 설정 오류 `UnpricedModel`·카운터 불변, `record` 는 관측 전용(비용 hard 한도 범위에서 `reserve` 없는 `record` 는 막히지 않고 카운터만 올림) / 요청 수 `entry` — ⓐ 같은 규칙·다른 `call_type` 범위(`scope=call_type` 규칙이 `call_type` 마다 카운터를 따로 세고 서로 안 막음) ⓑ `http` 규칙이 센 요청 안에서 ai 호출 두 번 → `call` 규칙 2 소비·`http` 규칙 1 소비 ⓒ `call_types` 제한 없는 `scope=call_type` 규칙(모든 `call_type` 이 각자 카운터로 셈) / 교착(MySQL 두 연결을 일부러) → 모듈 안 재시도 0·`Transient`·바깥 `atomic` 의 `record`·`settle` 허용(함께 롤백)·`reserve` 금지 / 규칙 선언 검사(분 창 토큰·비용 거부, `key:` 범위가 요청 수 아님 거부, 키 겹침) / 테넌트 값 — A 만 올리면 A 만 통과, `AI`·MCP 주체 쓰기 거부, 감사 한 행 / soft — 막지 않고 창마다 경보 한 번 / hard 예약 — 한도 직전에서 동시 예약 10건 → 합이 한도를 넘는 예약 0(장벽, PG·MySQL), 여러 카운터 중 하나만 막혀도 앞서 올린 것이 모두 롤백 / 정산·해제·만료 — 규칙 없는 예약(`holds` 비어 있음)의 만료도 `amounts`·`bucket_date` 대로 요청 수·`estimated_cost_usd` 가 쌓임, 같은 예약 두 번 정산 → 둘째 `False`, 만료가 먼저면 늦은 정산 `False`·ai 행은 `error` 한 번, `charge_reserved`, 예약 행 → `AiRun` 잠금 순서 교착 없음 / `expire`·`prune`·카운터 대조 알림 / 캐시 길 — 분 창 요청 수만, 거절 시도도 셈, 캐시 오류 → hard 는 503 `usage_unavailable` + `Retry-After: 1`·DB 쪽 롤백·DB 대체 카운터 없음, soft 는 통과, soft 는 캐시 길에서도 429 없고 경보는 창마다 한 번(`add`), 공유 백엔드 아닐 때 `E002` / 입구 표 — 입구마다 성공·초과(HTTP 경로 표·데코레이터·ai·`reserve`·`check`·`record`), kit 안 `complete` 호출은 `ai/service.py` 하나(AST), 날 `X-Forwarded-For` 무시, `limit_key_missing` 닫힘 / 가격 대조 — fake 원천으로 없음·다름·우리만 있음, 표를 고치지 않음, `--check` 종료 코드 / 다시 계산 — dry-run 은 쓰기 0, `--apply` 는 `estimated_cost_usd`·토큰·요청 수 그대로, 읽은 뒤 `record` 가 더한 버킷은 덮지 않고 보고, 카운터는 불변, 수입 행(`cost_usd=10`·토큰 0)은 다시 계산 뒤에도 그대로 / 어댑터 — 설치 없이 기동(빈 Slot), langfuse fake 가 Outbox 로 받고 바깥 실패가 기록을 막지 않음, prometheus 렌더 / 교차 테넌트 접근 거부 / ai 이전은 M5 「M17 합침」의 시험. 모두 fake 어댑터로 외부 계정 없이, 시험 하나 CPU 1.0초 안에서.
**범위 밖**: 청구서·결제 연동(M9 와 이으려면 별도 판), 대시보드 화면, 사용자별 요금제·크레딧 구매, 실시간 환율 조회, 새 알림 채널, 호출 한 건마다 행을 남기는 원장(일 버킷만 — 호출 단위 추적은 Langfuse 같은 외부), 분 창의 토큰·비용 한도, 슬라이딩 창, `record` 중복 제거 키, Redis 클러스터 전용 처리, 로그인 제한과의 통합. 다음 판 후보(이번 판에 없다): 캐시 길의 DB 대체 카운터, 버킷에서 카운터를 다시 만드는 도구(`recompute --counters`), `record` 중복 제거 키, 비용만 있는 수입 행의 다시 계산, 옛 pending 예약을 새 예약으로 잇는 롤링 이전, 캐시 길의 거절 시도 제외.

**앱 이전 길(앱 A — 첫 적용 앱)**: 앱 A 는 지금 일 버킷 표(테넌트·용도·모델·날짜별 비용 USD·단가 없는 호출 수)를 직접 두고, langchain 콜백으로 호출을 귀속하고, 단가 toml 을 LiteLLM 과 대조하는 명령과 Langfuse 를 쓰고, 채팅은 Redis 60초 창(방문자 20·테넌트 300·IP 60)·체험은 턴 수와 하루 $5 로 막는다. M17 로 옮기는 꼴: ① 단가 toml 을 읽어 `USAGE["PRICES"]` 로 넘기고(앱이 읽는다 — 키트는 toml 을 읽지 않는다) 대조 명령은 `kit_usage prices-diff` 로 바꾼다 ② 일 버킷 표는 앱 소유 데이터 마이그레이션이 `usage.import_buckets(rows)` 로 옮긴다 — 열 대응은 테넌트·용도(`call_type`)·모델·날짜 → 같은 이름, `cost_usd` → `cost_usd`, 단가 없는 호출 수 → `unpriced_requests`(토큰·요청 수 열이 없으면 0). 이 함수는 **넣기만** 하고(이미 있는 키가 하나라도 있으면 `Conflict` 로 통째로 취소) 컷오버 날짜 이전 행만 받는다(컷오버 날부터는 `record` 가 쓴다) ③ 막는 규칙이 없는 호출은 langchain 콜백 안에서 `usage.record(...)`(응답 뒤라 사실 기록)만 부른다. 비용·토큰을 막아야 하는 호출(체험)은 호출 앞 `reserve` → 응답 뒤 `settle`/`release` 로 한다 — `record` 만 쓰면 비용 한도 보장 밖이다. 요청 수는 호출 앞 미들웨어·`check` 가 막는다 ④ Redis 60초 창은 규칙 셋(`key:visitor` 20·`tenant` 300·`key:ip` 60, 분 창·요청 수, `entry=http`)과 `REQUESTS_BACKEND="cache"`(상태 백엔드 redis)로 옮기고, 체험은 `requests`·누적 규칙과 `cost_usd`·일 규칙($5)으로 옮기고 하루 $5 는 위 ③ 의 `reserve`/`settle` 로만 지킨다 — 앱의 지금 창이 고정 창이면 같고 슬라이딩이면 경계에서 달라진다 ⑤ Langfuse 는 `usage.exporter` 어댑터 설정으로 옮긴다. 순서: 규칙·단가 설정 → import → 같은 배포에서 앱의 옛 쓰기를 끄고 `record` 로 바꿈(이중 기록 금지) → 옛 표는 한 판 읽기 전용으로 두었다가 앱이 지운다(키트는 앱의 표를 지우지 않는다). 같은 판에서 앱 C 는 세기만 하므로(막는 규칙 없음) `record` 와 soft 규칙만 쓰고, 앱 D 는 월 USD 18 예산이라 `USAGE["RULES"]` 로 `ai.monthly.cost` 값을 18 로 덮는다.

### M18 Slack 연결·카드

**목적**: 테넌트가 자기 Slack 워크스페이스를 OAuth v2 로 연결하면, 앱이 채널에 카드를 올리고 단추 눌림을 받아 처리하고 카드를 다시 그린다. 모듈이 하는 일은 설치·서명 검사·테넌트 결정·사람 잇기·카드 게시와 다시 그리기·토큰 무효 표시이고, 카드 모양과 단추 뜻은 앱이 처리기·그리기 함수로 등록한다. 세부 규약은 [`spec/modules/slack.md`](../spec/modules/slack.md). 첫 적용 앱은 앱 A 다. 표기: **요구**는 대장 지시서의 확정 요구이고 **대표 결정**은 HTTP 를 django-ninja 라우터로 내보내 쓰는 앱이 메인 `NinjaAPI` 에 붙이는 꼴(2026-12-06, 0.10.0 의 다른 모듈과 같다)이며, `*(작업자 추정)*` 은 이 설계가 가장 작은 안으로 정한 세부다(PR 「열린 질문」과 같은 목록).

- **요구**: 설치(state 서명·1회·테넌트와 시작한 사람 결속, 실패 이유 넷(+작업자 추정 `already_connected`), 봇 토큰 `EncryptedField` 봉인) / 받기(v0 서명·5분 창, 테넌트는 서명된 본문의 `team.id` 로만, 3초 안 ack 뒤 Outbox, 재전송 한 번만) / 사람 잇기(`user.team_id` 일치·게스트 아님·메일이 그 테넌트 활성 멤버 한 명, 아니면 ephemeral 거부) / 보내기(카드 줄, `chat.update` 는 늘 현재 상태, 2시간 지난 카드는 「웹에서 여세요」) / 토큰 무효·앱 제거는 「다시 연결 필요」 표시와 보내기 멈춤(채널 설정은 앱 몫) / 앱이 들어간 공개 채널 읽기 / action_id 접두사별 처리기 등록.
- *(작업자 추정)*: 설치 줄 상태를 전이표(`connected`·`needs_reconnect`·`disconnected`)로 두고 `live_team_id` 로 「연결 중인 team 은 하나」를 DB 유일로 건다 / 게스트·메일은 서명된 본문에 없어 봇 토큰 `users.info` 로 읽는다 / 거부 응답은 `chat.postEphemeral` / 재전송 키는 `team_id:trigger_id` / 다시 그리기는 순번(`seq`)으로 옛 재시도를 건너뛴다 / 테넌트당 살아 있는 설치 하나(`already_connected`) / 사건 입구 `POST /kit/slack/events/` 한 개 / 스코프 `slack.read`·`slack.manage` / Slot `slack.api`(어댑터 `http`·`fake`). Spring·slash command·대화 봇·Enterprise Grid·사용자 토큰·모달은 없다(slack.md 「범위 밖」).

### M19 메일함 연결

**목적**: 테넌트가 Google(Gmail)·Microsoft(회사 계정) 메일 계정을 OAuth 로 연결하면, 앱이 그 계정으로 메일을 보내고 폴더를 읽는다. 모듈이 하는 일은 연결 줄·토큰 봉인·갱신(줄 잠금)·오류 가름(`needs_reconnect` 와 신호 `mailbox.connection.invalidated`)·공급자 API 얇은 감쌈(Gmail 보내기, Graph 보내기·답장·폴더 목록·delta·반송·보낸편지함 찾기)·검토 환경(공급자 주소 바꿈 + 가짜 서버)이고, 건·답장의 뜻은 앱 몫이다. 세부 규약은 [`spec/modules/mailbox.md`](../spec/modules/mailbox.md). 첫 적용 앱은 앱 A 다. 표기: **요구**는 대장 지시서의 확정 요구, `*(작업자 추정)*` 은 이 설계가 가장 작은 안으로 정한 세부다(PR 「열린 질문」과 같은 목록).

- **요구**: 연결 줄(테넌트·공급자·주소·계정 id 해제 아닌 줄끼리 유일·봉인 토큰·범위·상태·연결한 사람·delta 시작점·마지막 성공) / Google 범위 `openid email gmail.send` 만, Microsoft `organizations`·첫 연결 `Mail.Send`·늘리기 `Mail.Read` / state 를 세션·테넌트·권한에 묶음 / 실패 이유 여섯 / 같은 계정만 다시 연결 / 갱신은 줄 잠금 안 다시 읽기 / 오류 가름 표 / 검토 환경 설정·명령 한 표.
- *(작업자 추정)*: 신호 이름 `mailbox.connection.invalidated` / 요구 밖 실패 이유 `already_connected`·`account_mismatch` / delta 시작점을 연결 줄의 `cursors`(폴더별) 한 칸에 두고 `ack_delta` 로 앱이 확인한 뒤 쓴다 / 본문 읽기 `get_message` 한 함수 / 강제 갱신 뒤에도 401 이면 `needs_reconnect`(이유 `unauthorized`) / `delta(since=)`·`mailbox_not_allowed` / 스코프 `mailbox.manage`·`mailbox.read`. **확정 요구와 다름**: Microsoft 끊기는 철회 호출이 없고 토큰만 지운다(앱 단위 철회 API 가 없다 — `revokeSignInSessions` 는 사용자 전체 세션을 끊고 `User.RevokeSessions.All` 이 필요). 푸시·Gmail 받기·개인 Microsoft 계정·공유 사서함·앱 전용 권한·메일함 쓰기는 없다(mailbox.md 「범위 밖」).

---

## 5. 의존 그래프

```
core ──┬── audit ── perm ──┬── auth ── mcp
       │                   ├── sheets ←─ jobs+storage(대용량 내보내기)
       │                   ├── storage ── documents ←─ notify
       │                   ├── ai ←─ jobs(주기 규칙), notify, mcp(연결 목록)
       │                   └── usage ──→ ai(월 예산 예약·정산)  ←─ jobs(만료·정리), 상태 백엔드 redis(분 창)
       ├── notify
       ├── jobs ──┬── payments(재조회·정산 마감) ── commerce(결제 확정·환불)
       │          ├── privacy(파기·재암호화)
       │          └── ai(주기 규칙)
       └── ops ←─ jobs, notify, storage
ui ←─ spec/openapi (core 목록·audit·ai·sheets·storage)
privacy ── inquiry ←─ jobs(보관·시도 표 정리), notify(접수 알림·답장 메일), audit(요청 IP·`TRUSTED_PROXIES`·`AccessLog` 문맥)
core ──┬── perm ── slack ←─ audit(감사·보안 기록), privacy(봇 토큰 봉인 키), 코어 Outbox·전이표
core ──┬── perm ── mailbox ←─ audit(감사·보안 기록), privacy(토큰 봉인 키), 코어 Outbox·전이표·이벤트
```

모듈 의존은 「반드시」(없으면 설치 시 시스템 점검 오류)와 「기능별 필수」(그 기능만 없음 — 호출 시 501 `feature_unavailable`, 해당 설정·선언이 있으면 `kit_check`·시스템 점검 오류)로 나눈다. jobs는 core 위에 얹힌 얇은 앱이라, 기능별 필수로 요구될 때 함께 켜는 것을 기본 설치 안내로 한다.

| 모듈 | 반드시 | 기능별 필수 (그 기능 → 필요 모듈) | 있으면 쓴다 |
|---|---|---|---|
| core | — | — | — |
| audit | core | — | privacy(마스킹) |
| perm | core, audit | — | — |
| auth | core, perm, audit | — | — |
| mcp | auth, perm, audit | `approval="human"` 도구 → ai | privacy |
| ai | core, perm, audit, usage(월 예산 예약·정산 — 없으면 `kit_ai.E302`) | 주기 트리거 규칙 → jobs / 「발송」 액션 → notify | mcp, privacy |
| usage | core, perm, audit | 예약 만료·정리 → jobs / 분 창 요청 한도(캐시 길) → 상태 백엔드 redis / 단가 대조·내보내기 → 어댑터(httpx, `[usage]`) | — |
| notify | core | — | audit |
| sheets | core, perm, audit | 10만 줄 초과 내보내기 → jobs, storage / 오류 파일 내려받기 → storage(없으면 응답 본문으로 직접) | privacy |
| ui | spec/openapi | — | — |
| storage | core, perm | — | — |
| jobs | core | — | notify |
| payments | core, audit, perm, jobs(재조회) | 정산서 → documents / 환불 승인 → ai | — |
| commerce | core(Outbox·전이표·이벤트·Slot), audit, perm, payments | — | privacy(구매자 정보 마스킹) |
| inquiry | core(테넌트·Outbox·이벤트·전이표·오류 체계·`EncryptedField`), audit(`client_ip`·`TRUSTED_PROXIES`·감사), perm(스코프), privacy(봉인 키·`AccessLog`·`RetentionPolicy`·`reveal`), jobs(보관 정책 등록·시도 표 정리 — 정책 등록 때 없으면 오류) | 접수 알림·메일 답장 → notify(없으면 `reply`는 501 `feature_unavailable`, 알림 설정이 있으면 `kit_check`·시스템 점검 오류) | — |
| slack | core(테넌트·Outbox·전이표·오류 체계·`EncryptedField`·Slot), audit(감사·보안 기록), perm(스코프·멤버십 실효 스코프), privacy(봉인 키) | 설치 연결 주소·서명 검사 키 → 설정(`SLACK`·Slot `slack.api`, 없으면 `kit_slack.E001`·`E002`, 어댑터 `API_BASE` 가 뿌리 주소가 아니면 `E003`) | — |
| mailbox | core(테넌트·전이표·이벤트·오류 체계·`EncryptedField`·Slot·바깥 호출 관문), audit(감사·보안 기록), perm(스코프), privacy(토큰 봉인 키) | 공급자 주소·클라이언트 키 → 설정(`MAILBOX`·Slot `mailbox.provider`, 없으면 `kit_mailbox.E001`·`E002`) | — |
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
| K08 | 인증 소셜: `ProviderCaps` — 구글(OIDC)·카카오(OAuth+사용자 API)·네이버(OAuth+`/v1/nid/me`), 가짜 제공자 셋(공식 문서 예시 응답 고정본), 외부 신원 연결·해제(최근 인증), 원본 키트 `login`·`testing` 이식. 실제 개발자 앱 로그인은 L03 | K07 |
| K09 | 인증 자원 서버: 원본 키트 `tokens`·`resource`·`django` 이식, `TRUSTED_ISSUERS`·`FederatedSubject(iss, sub)`·`FederatedClient`·클라이언트 서비스 역할, 외부 issuer 토큰으로 데모 API 호출 | K05 |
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

차례: 사슬 C(K21–K24) → **이 사슬**(Y01–Y18) → Slot 사슬(6.2a X01–X04) → 사슬 D(6.3). 두 사슬 모두 `ai`·`notify` 코드를 옮기고 Slot 경계가 ① 오류 체계·③ 전송기를 쓰므로 나란히 돌리지 않는다. 이 사슬도 한 줄로 돈다(같은 파일 `ai/`·`notify/`·`core/worker.py`를 많이 만진다 — 「앞 티켓」은 실제 의존, 실행은 번호 순). 티켓 하나는 작업자 한 명이 도구 호출 약 100회 안에 끝낼 크기다.

공통 완료 조건(모든 Y 티켓):

- **입구마다 시험** — 그 티켓이 건드린 도구의 M0.2 입구 표에서 그 티켓 몫의 입구마다 성공·거부 시험. 그 티켓에 없는 입구는 표에 「해당 없음 — <티켓>」.
- **기존 동작 호환 벡터** — 옮기기 **전에** 지금 동작을 `spec/vectors/core/compat/<도구>/`에 찍고(첫 커밋), 옮긴 뒤 같은 벡터가 통과. 의도한 변경은 M0.2 「옮길 때 동작 보존」 C1–C10 중 그 티켓에 적힌 것뿐.
- 기존 단위·데모 시험 전부 그대로 통과, `spec/modules/core.md`·벡터 갱신, 데모 시나리오 시험 하나.
- 실패 경로 — 각 행의 「실패 경로」 시험이 있다. 마이그레이션이 있는 티켓은 되돌림(`migrate <앱> <이전>`) 시험.

| 티켓 | 조각 | 완료 조건 · 실패 경로 | 앞 티켓 |
|---|---|---|---|
| Y01 | 오류 바탕: `core.errors` 갈래 여섯·`KitConfigError`·`headers()`·`audit`·`as_kit_error`·`http_answer`·`tool_result`·`worker_outcome`(표만 — 연결은 Y04)·`cli_exit`, 오류 계약표(`spec/modules/core.md` — 경계·code·상태·머리·보안·`extra`·공유 허용 클래스 쌍·래퍼·비표준 경계), 계약 대조 시험(클래스·직접 응답 AST·래퍼·동적 code), `Http404`·`PermissionDenied` banned-api | 호환 벡터를 지금 코드에서 먼저 찍음(전체 오류 — Y02–Y04가 씀). 실패: 클래스 쌍 밖 code 공유 → 시작 검사 오류, 계약표 밖 직접 응답·래퍼 밖 호출·래퍼에 변수 상태 → 실패, 벡터 없는 계약 행 → 실패 | K24 |
| Y02 | 오류 이전 — HTTP 경계: core·auth·perm·ai·sheets·notify `KitError`를 갈래로(① 놓는 표), 미들웨어 자체 거부·auth 자원 서버(`WWW-Authenticate`)·웹훅 직접 응답·OAuth·OAuth authorize 리다이렉트·`readyz` 비표준 등록, auth `TenantRequired` → `NoTenantContext` 하위·`TenantMismatch` 옮김(C9), HTTP 경계의 설정 오류 정제·알림 | 입구: ① 입구 표의 뷰·미들웨어·자원 서버·OAuth 둘·웹훅·`readyz`·시트 줄·CLI. 실패: `invalid_token` `http` 두 튜플 벡터, `TenantMismatch` 보안 기록 유지, `MessageNotQueued`·`Unencodable`·`TooLong` 벡터, 설정 오류 응답에 클래스 이름 없음 | Y01 |
| Y03 | 오류 이전 — MCP: `ToolError` 없앰(C3), MCP 전송(`invalid_token` `mcp-transport` 튜플·`origin_forbidden`·`_json` 래퍼)·인자 파싱(-32602)·스코프 challenge·`ConfirmRejected` 감사 `denied` 보존, 도구 안 설정 오류 → `isError` `internal_error` 유지 + 알림 | 입구: MCP 넷. 실패: 같은 `Conflict` → `isError`, 설정 오류 → `isError` `internal_error`(`-32603` 아님)·감사 `tool_error`·알림 1 | Y01 |
| Y04 | 오류 이전 — 워커: Outbox `Retry`/`GiveUp`/`Uncertain`·notify `TemporaryError`/`PermanentError`/`UncertainError` → 갈래, `worker_outcome`(`send`·`run`)을 Outbox 워커·`kit_jobs`에 연결(C1·C2), `lookup` 단계 지금 동작 보존(E1 벡터), Message 보존 계약 벡터(`notify-message`) | 입구: Outbox·`JobRun`. 실패: `NeedsHuman` `send` → `unknown`·`failed` 콜백 1·대체 발송 0, 만료 회수 → `lookup`부터·재시도 대기 행 → `lookup` 0회, 콜백 예외 → 상태 유지·로그, 같은 `Conflict` → `dead`·`failed`(재시도 0). **E1(#80) 회귀**: 만료 회수 `lookup`이 일시 예외를 내고 재시도 여유가 있을 때 → `pending` 복귀 뒤 다음 집기는 `lookup` 0회·`send` 1회(지금 동작 고정 — #80에서 바뀐다) | Y01 |
| Y05 | 전이표 바탕: `core.transitions`(`StateMachine`·`Edge`(`where`·`manual`·`ANY`·도착 상태 하나)·`initial`·`can`/`check`·`transition`(+`guard`)·`transition_or_raise`·`as_table`·`IllegalTransition`), 시작 검사(`kinds` = 열거형, 끝 상태 간선), `MACHINES` 사전 | 시험용 모델(`tests/` 앱)로: guard 어긋남 → 0행, 두 연결 같은 행 → 하나만(PostgreSQL·MySQL), SQLite는 한 연결 순차 시험만, 표 밖 전이 → `IllegalTransition`, `as_table` 벡터 | Y01 |
| Y06 | 상태 쓰기 검사기 `tools/check_transitions.py`(기본 거부 꼴 전부·receiver 판정·admin 점검 `kit_core.E121`·마이그레이션 표지), 대상 목록은 `MACHINES` + 아직 안 옮긴 넷의 이름 목록(옮길 때마다 빠짐) | 검사기 자체 시험: 꼴마다 부정 사례(동적 `**changes`·`update_fields` 변수·`bulk_*`·`raw`·`setattr`·admin·별칭·인자 receiver·`getattr` receiver) 잡힘, 다른 모델 쓰기·임대 열 쓰기·주석·생성 출처로 해석된 같은 앱 비대상 인스턴스(`Message`·`UsageCounter`) 쓰기·보호 열 없는 리터럴 쓰기 통과. 지금 코드에서 잡히는 자리 목록을 「옮길 자리」로 남김(Y07·Y08이 지움) | Y05 |
| Y07 | Outbox·`JobRun` 전이표: 두 표, 헬퍼 `claim`·`_retry`·`_finish`·`_again`·`settle`·호출 취소의 상태 쓰기를 `transition(guard=…)`로(임대 코드는 그대로), Outbox `requeue` 수동 간선 + `outbox.requeue()`(재큐 한 길)·topic별 재큐 적격 훅 `requeue_check`·`kit_outbox requeue`, `JobRun` `close_ok`·`close_failed` 도착 상태별 간선 | 입구: ② 입구 표 Outbox·`JobRun`. 실패: 임대 만료 경계(정각·1ms 뒤) 지금 결과 벡터, `requeue` 뒤 옛 `attempts` 쓰기 0행·재시도 몫 `MAX_ATTEMPTS`, 재시도 대기 행 안 집힘, 부모 무임대 행 회수 안 됨, 임대 길이(본문 있는 작업 `LEASE_MARGIN + timeout`·부모·미등록 `LEASE_MARGIN`) 벡터, 훅이 거부한 재큐 → 상태·`attempts` 불변. **E2(#81) 회귀**: 같은 묶음 두 번째 행 실행 전에 시계가 임대를 넘을 때 → 재확인 없이 실행하고, 다른 워커의 재집기 전·후 옛 `attempts`의 마감 쓰기는 각각 1행·0행(지금 동작 고정 — #81에서 바뀐다) | Y04, Y06 |
| Y08 | `ImportJob`·`AiRun` 전이표: `ImportJob` `initial`(validated) + 간선 다섯(`_claim`·`_release`·`purge_expired` 포함 — `finish`·`revert`·`fail`·`expire`는 `ANY`, 지금 PK 저장 그대로), `AiRun` 생성·`settle_ok`·`settle_refused`·`settle_error`(`ANY` + `settled_at IS NULL`)·`settle_stale`, 검사기 「옮길 자리」 0 | 입구: ② 입구 표 둘. 실패: `purge_expired`가 committed·failed 행 상태 불변·committing 건너뜀, 재검증 실패 → `validated`로 돌아가 다시 확정 가능, NULL·같은 시각 `commit` 회수 벡터, `AiRun` 이중 정산 → 둘째 0행. **E3(#82) 회귀**(PostgreSQL): 첫 확정이 임대 만료 뒤 두 번째 확정의 커밋보다 늦게 끝날 때 → 양쪽의 줄 쓰기·최종 상태·동기 신호(`import_committed`)가 지금 코드와 같다(지금 동작 고정 — #82에서 바뀐다) | Y06 |
| Y09 | `PhoneNumber` 바탕: `core.phone`(문법·괄호·무구분·번호 계획·050x 11–12자리·`canonical`·`from_canonical`·`accept_kind`·`RawPhone`·`InvalidPhone`)·`PhoneNumberField`·`phone.json` 벡터, 시트 입구(`reader._phone` 숫자 보정·`cells` 출력)·`format_phone` 지움·`kit_core.W201`(C7) | 입구: ⑥ 입구 표 엑셀 둘·모델 입력. 실패: 벡터 전부, 왕복, 줄 오류 `invalid_phone`, 내보내기 옛 값 원문 | Y01 |
| Y10 | `PhoneNumber` 알림: `notify.send`·`queue_message`·`recipient_for`·대체 발송 입구에 `parse`, 채널 정책 `ACCEPT_KINDS`(채널별 → `*` → mobile)·옛 휴대 기본 거부·대체 발송 재검사, 기본 멱등 키 `canonical` + 정규 별칭 `default_alias`(칸·유일 제약·기존 행 채움 — 기존 키 유지), 대기 `Message` `recipient` 이전, 목록 필터 `__in`, 마스킹 규칙(K30이 씀) | 입구: ⑥ 입구 표 알림·필터·마스킹. 실패: 하이픈 모양으로 대기한 발송을 E.164·숫자만 모양으로 다시 → 새 행 0(그 반대도), 같은 번호 두 모양 동시 요청 → 1행, 기존 행 `idempotency_key` 불변, `invalid_phone` 최종 실패 → 대체 0, 대체 채널 정책 거부 → 대체 0, email 채널 무영향 | Y04, Y09 |
| Y11 | `OptOut` 정규화·병합: 쓰기·대조(`canonical` + 원문), 병합 마이그레이션(비가역)·`OptOutMerge` 표 | 입구: ⑥ 입구 표 `OptOut` 둘. 실패: 옮기기 대조 시험 전부(채널 무관 거부 유지), 되돌림 → `IrreversibleError`. **OptOut 의미 보존**: 정규 표기 행이 이미 있고 더 오래된 원문 행이 합쳐질 때 → 남는 행의 일자는 가장 이른 `created_at`, `OptOutMerge`에 병합 이력, sms·lms·alimtalk 모두 같은 거부 | Y10 |
| Y12 | 관문 바탕: `core.outbound`(`public`·`configured`·출처별 비밀 `Header`·`FormField`·`Signer`·`bearer`·교차 출처 판정·정규화·허용 계열·연결 확인·리다이렉트 GET·HEAD·호출 단위 효과·단조 마감·해석 풀·`Limits`(+`HEALTH`)·`OutboundRefused`·`OutboundFailed(stage, effect)`)·`testing.FakeNetwork`, CIMD `SafeFetcher`를 여기서 뽑아 CIMD가 씀, banned-api. **구현 묶음과 완료 순서**(묶음마다 따로 시험·커밋): ⓐ 주소 판정(순수 — 정규화·허용 계열·`outbound-addresses.json`) → ⓑ 전송 층(`Resolver`·해석 풀·`Connector`·IP 고정·`getpeername`·단조 마감·`Limits`·`OutboundFailed(stage, effect)`·`FakeNetwork`) → ⓒ 전송기(`public`·`configured`·리다이렉트·호출 단위 효과·비밀 `Target`·`bearer_to`·교차 출처) → ⓓ 실소켓 시험 하나 → ⓔ CIMD 이전·banned-api | 입구: CIMD. 실패: 거부 벡터 전부, 재결속·리다이렉트(둘째 홉 거부 → `effect=possible`)·흘림·압축·느린 해석·해석 풀 포화, 비밀 주입 자리 셋·비밀마다 대상 요청만(같은 전송기의 다른 요청엔 0)·교차 출처 거부, 실소켓 시험 하나 | Y01 |
| Y13 | 관문 이전 — 인증: 소셜(`_exchange` `FormField`·`_fetch_profile` `bearer`·discovery 다음 홉)·JWKS를 전송기로(C5), 재설정 메일 SMTP 경계(동기 — 지금 응답 벡터·시간 한도 점검) | 입구: ③ 입구 표 소셜·JWKS + 관문 밖 SMTP ②. 실패: 사설 해석 → 연결 0, 다른 출처 `userinfo` → `OutboundRefused(credentials)`, 응답 읽기 실패 → `SocialLoginFailed` 그대로 | Y02, Y12 |
| Y14 | 관문 이전 — AI·솔라피: AI 제공자(`Header`)·솔라피(`Signer`)를 전송기로 — 어댑터 생성자 `(options, *, transport=None)`(계정 `account`는 X01·X02가 더한다), AI 미확정(C10 — 대체 0·예약액 정산), notify smtp 채널 경계(`DATA` 뒤 → `unknown`·시간 한도 점검) | 입구: ③ 입구 표 AI·솔라피 + 관문 밖 SMTP ①. 실패: 입구마다 사설 해석 → 연결 0, 솔라피 응답 읽기 실패 → 재조회 0·`unknown`·전달 상태 조회 실패 → 메시지 상태 불변, AI `effect=possible` → 대체 0·`provider_uncertain`, `effect=none` → 대체 1회. **AI 미확정 끝까지**: 응답 읽기 실패를 가짜 어댑터가 아니라 `FakeNetwork`(응답 머리 뒤 끊김)로 일으켜 실제 실행 경계(`ai` 실행 함수 → HTTP 뷰)까지 흘릴 때 → 제공자 호출 총 1회, 예약액으로 1회 정산(`settle_error`), `error_code=provider_uncertain`, 공개 응답 503(`AiUnavailable`) | Y08, Y10, Y12 |
| Y15 | 운영 설정 — 저장·쓰기: `core.ops` 선언·`OPS` 사전·`OpsSettings`(전역 행 미리 — 마이그레이션·`kit_core.E131`)·`OpsSettingChange`·upsert·제약 이름 판정·쓰기 행렬·`trusted_entry`·`migrate_values`·`audit.record_change`·`PATCH /kit/ops/settings`·`kit_ops set`·읽기 전용 admin, 검사기 대상에 더함 | 입구: ④ 입구 표 쓰기 넷. 실패: 다른 테넌트 지정 → `NotFound`, `global_only`, 테넌트 첫 쓰기 경합(PostgreSQL·MySQL), 다른 제약 오류 삼키지 않음, 감사 실패 → 0, 감사 미설치 → 이력만, `system` 흉내 → 거부 | Y06 |
| Y16 | 운영 설정 — 읽기: `get()`·`ops_scope`(테넌트 키·토큰 복원·비동기)·쓰기 뒤 스냅숏 전체 버림·`read_scope` 숨김, `TenantMiddleware`·워커·`kit_jobs` 하위 실행·관리 명령에 범위 연결, `GET /kit/ops/settings`·`kit_ops list` | 입구: ④ 입구 표 읽기. 실패: 열 번 `get()` → SELECT 1, 테넌트 순회 시 테넌트마다 1, 커밋·바깥 롤백·중첩·자식 task 쓰기 뒤 값 | Y15 |
| Y17 | 구독 바탕: `core.events`(`emit`·봉투·`event_key` 정규 직렬화·`@subscriber`·`SUBSCRIBERS`·`core.event` 처리기·제약 이름 판정·`lookup`의 처리 표 확인·효과 입구 가드·수신 기한·`core.event` 재큐 적격 훅 등록)·`ProcessedEvent`(영속), `subscribers.py` AST 검사. **구현 묶음과 완료 순서**(묶음마다 따로 시험·커밋): ⓐ 저장(`event_key` 직렬화·`ProcessedEvent`·제약 이름 판정) → ⓑ 발행(`emit`·봉투·`received_at`·`@subscriber`·`SUBSCRIBERS`·선언 검사·펼치기) → ⓒ 배달(`core.event` 처리기·`lookup` 처리 표 확인·수신 기한·`requeue_check("core.event")` 등록) → ⓓ 효과 가드(표지·전송기 `fetch`·`channel_for`·`provider`·`GuardedBackend`·`kit_core.E141`·`get_connection(backend=)`·`smtplib.SMTP` banned-api·`subscribers.py` AST — Slot 해석 가드는 X01·X02) | 입구: ⑤ 입구 표(재큐 제외). 실패: 다른 무결성 오류 삼키지 않음, 키 직렬화·NULL·동시 INSERT(PostgreSQL·MySQL), 다른 테넌트 같은 바깥 id 각자 1번, 헬퍼 경유 직접 효과(전송기·`channel_for`·`provider`·`send_mail`) → `SubscriberSideEffect`, 배달 밖 같은 호출 통과, `kit_outbox requeue`로 기한 밖 `core.event` 행 → 거부·상태 불변 | Y07, Y16 |
| Y18 | 이벤트 11개 이전: 이벤트마다 호환 칸·벡터를 먼저 찍고 `Signal.send` → `emit`(동기 신호 그대로, AI 정산 신호는 커밋 전 그대로), `kit_events dead/requeue`(Y07 `outbox.requeue()` 한 길 — `kit_outbox requeue`와 같은 경로·같은 훅) | 입구: ⑤ 입구 표 재큐. 실패: 이벤트마다 신호 인자 벡터 불변, auto 제안 연속 두 이벤트 순서, 롤백 → 행 0, global 이벤트 `tenant_id` null, 수신 기한 밖 재큐 거부(두 CLI 같은 결과), AI 정산 두 길 | Y17 |

Slot 사슬과의 이음(6.2a): X01 앞 = Y03(MCP 설정 오류)·Y14(솔라피 생성자 `transport` — X01이 `account`를 더한다)·Y18(코어 도메인 도구 사슬 끝), X02 앞 = Y14(AI 생성자·`FakeNetwork`·`Limits.HEALTH` — X02가 `account`를 더한다), X03은 `MACHINES`(Y05)·`OPS`(Y15)·`SUBSCRIBERS`(Y17)도 `Registry`로.

**후속(이 사슬 밖 — 착수 조건이 생기면)**: `Proposal`·`RuleRun`·`Message`·`Payment` 전이표 적용(② 「후속」), 임대 한 벌 합치기, 예산 초과 규칙의 `next_period` 정책, 기존 결함 E1–E3 고침(#80·#81·#82).


### 6.2a Django — 코어 확장 (사슬 C → 코어 도메인 도구 사슬 → **Slot 사슬** → 사슬 D — D6)

M0.1을 세우고 지금 있는 어댑터·등록부를 옮긴다. 차례는 사슬 C(K21–K24) → 「코어 도메인 도구」 사슬(6.2b Y01–Y18 — 오류 체계·전송기 포함) → 이 사슬 → 사슬 D(K25–K27). X01은 사슬 C와 나란히 돌리지 않는다. 사슬 D의 새 어댑터는 처음부터 Slot 꼴로 만든다.

공통 완료 조건(모든 X 티켓):

- 동작 그대로 — 기존 단위·데모 시험이 import와 덮어쓰기 호출만 M0.1 이전 표대로 바꾼 채 전부 통과(의도한 변경은 이전 표 「비고」에 적은 것뿐).
- **입구마다 시험** — 그 티켓이 건드린 규칙을 M0.1 「공통 해석 경계」 입구 표의 입구마다 하나씩 시험한다(HTTP·워커·관리 명령·bind·기록 조회·health·점검·시험 override — 그 티켓에 없는 입구는 「해당 없음」으로 표에 적는다). 한 입구에서만 시험한 규칙은 완료가 아니다.
- `spec/modules/core.md` 「확장」 절과 `spec/vectors/core/ext/`에 그 티켓 몫의 규약·벡터(Spring S01이 같은 벡터로 돈다).

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| X01 | 코어 확장 바탕 + 알림 채널 이전: `sandcorp_kit.core.ext`(`Slot`·`Slots`·`Adapter`·`Health`·`Registry`(`identity`·`validate`·봉인)·`isolated()` autouse 고정구)·**공통 해석 경계** ①–⑥과 오류(`SlotMisconfigured`·`DemoModeViolation`·`FakeNotAllowed`·`RegistryConflict` 등 — 코어 오류 체계 위)·설정 `SLOTS`·`ADAPTERS`(계정 별칭·`ID`·`OPTIONS`, `TENANTS`는 X04)·`DEMO_MODE`·`ALLOW_FAKE`·`TESTING`·system check `kit_core.E1xx`·`E111`·WSGI 기동 검사·`tools/check_adapters.py`(같은 CI 단계)·최소 설치 CI 잡, `notify.channel` Slot으로 smtp·solapi·fake 이전(능력 `lookup`·`tracks_delivery`, 대체 사슬 `alimtalk` → `sms`, `(options, *, account, transport=None)` 생성자(Y14의 `transport` 위에 `account`를 더함), 계정 `SENDER`를 `message_body`까지, `kit_notify.E001` 계정마다, `default`로 빠진 키 채움), `kit_slots list`. 데모(K14의 「예약 확정 메일」·하루 전 알림톡 — 이미 있음)가 Slot 해석으로 돈다. 실패 경로: 데모 settings에 `DEMO_MODE=1` + smtp 바인딩 → check 오류, check를 건너뛴 HTTP·워커·관리 명령에서도 `DemoModeViolation`·SMTP 연결 0 / `ALLOW_FAKE` 없음 + 빈 채널 → `DEBUG=True`여도 같은 세 입구에서 `FakeNotAllowed`, `check --deploy` E111 / 솔라피 계정에 `SENDER` 없음 → E001, fake·smtp만이면 통과 / extras 없는 최소 설치에서 키트 적재 | 사슬 C(K24), Y03(오류 체계 — 설정 오류·MCP 경계), Y14(솔라피 생성자 `(options, *, transport=None)` — X01이 `account`를 더한다), Y18(코어 도메인 도구 사슬 끝 — 등록 표 셋), K14 |
| X02 | AI 제공자 이전 + 연결 상태 + health: `ai.provider` Slot(생성자에 `account`를 더함(Y14의 `transport` 위), 열린 keyed, `default="same_name"`, anthropic·openai·fake, 해석마다 새 인스턴스, `UnknownKey`는 `KeyError` 상속)·`ai.checks` 고정 집합을 Slot 검사로·`ai/connections.py`가 `slot.describe`를 읽음(응답 키·정렬 그대로)·`health()`를 anthropic·openai·solapi에(엔드포인트는 문서 근거와 함께 `spec/modules/core.md` 표에 고정, 근거 없으면 `unknown`)·health 호출 규칙(절대 기한 3초·계정 중복 제거·15분·동시 4·예산 20초·429)·`kit_check --health`. 데모 대시보드 `summary.daily`가 Slot으로 돌고, 이름이 `Fake`로 시작하지 않는 고객 fake 어댑터도 `GET /kit/ai/connections`에 `fake`로 나옴. 실패 경로: DNS 지연 가짜 → 3초 안에 `down`, 모든 계정 `down`이어도 기동·`kit_check` 기본 통과, 연결 응답 중 어댑터 생성·`health` 0 | X01, Y14(AI 생성자 `(options, *, transport=None)`·전송기·`FakeNetwork`·`Limits.HEALTH` — X02가 `account`를 더한다), K18 |
| X03 | Registry 이전: MCP `TOOLS`·AI `ACTIONS`·조건 연산자 `OPERATORS`·Outbox `HANDLERS`·jobs `JOBS`·sheets `SHEETS`를 `Registry`로 — 모듈 필수 검증을 `validate`로 옮김(sheets `save_row`·유일 제약, MCP 예약 인자·구체 스코프·쓰기 서비스 경계, jobs 값 검사), 모듈별 `identity`·조회 동작은 M0.1 표대로, 공개 데코레이터·조회 함수(`find`·`all_*`·`get`·sheets `register`·`registered`) 이름 유지, MCP 시험 도우미 `registered`와 `unregister`를 `override`로, `test_jobs.py`의 `jobs` 고정구를 `JOBS.override({}, clear=True)`로, 봉인, Outbox topic 겹침 감지, `kit_slots list`에 Registry 표, M0.2 등록 표 셋 `MACHINES`·`OPS`·`SUBSCRIBERS`를 `Registry`로(M0.1 표의 identity·validate — 공개 선언·조회 이름 그대로). 데모 앱이 같은 MCP 도구 이름을 다른 handler로 두 번 등록하면 check 실패. 실패 경로: 공개 `SHEETS`·`TOOLS`·`MACHINES`·`OPS`·`SUBSCRIBERS`에 검증을 어기는 값(끝 상태 간선·범위 밖 기본값·`events.md`에 없는 이벤트 등)을 `register`·`replace`·`override` → 각각 거부 / 모듈 재적재 흉내(새 함수 객체·같은 identity) → 충돌 없음 / 봉인 뒤 지연 등록 → 오류 | X01, K12, K15, K17, K20, Y05·Y15·Y17(`MACHINES`·`OPS`·`SUBSCRIBERS`) |
| X04 | 계정 정체성 + 테넌트 바인딩: 계정 `TENANTS`(허용 목록·`"*"`)·`SlotBinding`(계정 이름만)·`bind()` 하나·해석 순서(테넌트 → 설정 → default)·`SlotTenantRequired`·`kit_slots bind/unbind/accounts/unassigned/assign`(감사 `core.slot_binding.changed`)·`Message.adapter/account_id`를 `sending` 저장과 함께 고정·`WebhookEndpoint.account_id`·(tenant, adapter, account_id, provider_id) 유일과 웹훅 조회 범위·`resolve_recorded`·기존 행 마이그레이션·`kit_check`의 바인딩·미확정 기록 계정 검사 함수(K32가 부른다). 데모 다중 테넌트 두 학원이 서로 다른 솔라피 계정(fake, 계정 `ID` 기록)으로 알림톡. 실패 경로: 바인딩 바꾼 뒤 앞 메시지 상태 조회는 옛 계정 / 발송 시작 저장 직후 워커 종료 + 바인딩 변경 → 재시도는 옛 계정 / 같은 별칭을 다른 `ID`로 → 옛 메시지는 `unknown`·알림 / B 전용 계정을 A에 bind → 거부, DB 직접 행 → 해석 거부 / 같은 테넌트 두 계정의 겹친 `provider_id` → 각자 자기 기록 / A 엔드포인트로 온 B 메시지 id → 무시·보안 기록 / 정책을 기동 뒤 바꿈(`bind`로 fake 아닌 계정을 `DEMO_MODE` 테넌트에) → 다음 해석 거부 / 옛 엔드포인트의 정상 웹훅 → 옛 계정으로 재조회 / 같은 웹훅 중복 id → 재조회 1번 | X01, K14 |

**후속(착수 조건이 생기면)**

| 티켓 | 조각 | 앞 티켓 · 착수 조건 |
|---|---|---|
| X05 | DB 비밀(셀프 온보딩): 테넌트가 화면에서 자기 PG·대행사 계정을 넣고, 비밀은 `EncryptedField`로 DB에 — 비밀 수명주기(발급·회전·폐기·감사)와 권한 모델(누가 넣고 바꾸나)을 이 티켓의 스펙에서 먼저 정한다 | K31, X04 · 수요가 생기면 |

### 6.3 Django — 2차

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| K25 | 저장소: `StorageBackend`(Slot `storage.backend` — local·s3·fake, `[s3]`는 어댑터 모듈 안에서만)·`StoredFile`·임시 키 PUT → 한 번 읽기로 검증·불변 키 쓰기(선택 조건부 서버 복사 + 재확인)·서명 GET·`KitFileField`, 데모 수강생 첨부 파일 | K05, X01 |
| K26 | 결제 공통·토스: `Gateway`(Slot `payments.gateway`·능력 집합·테넌트별 상점 바인딩)·`Payment`(미확정 상태·결속 검사)·환불 예약·판 번호 조건부 상태 저장(충돌 시 재조회)·웹훅(중복·역순, `eventId` 없는 웹훅은 매번 재조회·멱등 반영)·정기 재조회 작업, 데모 수강료 결제와 환불(사람 승인) — fake 토스와 문서 예시 고정본으로. 토스 테스트 키 샌드박스는 L01. `Payment` 전이표(M0.2 ②)·PG 호출은 관문(M0.2 ③). | K12, K04, K15, K19, X04 |
| K27 | 결제 포트원·일할·정산: 포트원 V2 어댑터(`paymentId` 조회 검증, 수동 승인 능력 `manual_confirm`, 문서 예시 고정본), `prorate` 벡터, `SettlementPeriod`·마감 작업·`fee_rule`, 데모 중도 환불(학원 정책은 `example/policies.py`)·월 정산 마감 | K26 |
| K28 | 문서 PDF: 템플릿·렌더링 경계(fetcher·시간·메모리)·연번·발행·해시, 데모 견적서·정산서 PDF(추출 텍스트·글꼴 검사) | K25, K27 |
| K29 | 전자서명(간이 — D2): 문서 판 결속 서명 요청·연락처 코드(시도 제한)·서명 방식 동의·서명·완료본 교부·`verify` 명령·감사 해시 사슬(K04 `HASH_CHAIN`), 데모 수강 계약서 서명(코드는 fake 채널로 받음) | K28, K14 |
| K30 | 개인정보 노출: `pii` 표시·마스킹(API·엑셀·감사·AI 입력)·`reveal`·`AccessLog`(다운로드 사유·K04 해시 사슬·보관 기간)·`access-review`, 데모 「수강생 전화는 마스킹, 원장만 원문 열람, 엑셀 내보내기에 사유·접속기록」 전화 마스킹은 `PhoneNumber`(M0.2 ⑥). | K17, K18, K04 |
| K31 | 개인정보 암호화·파기: `EncryptedField`·키 회전/재암호화/운영 제거/복구 키 보관/폐기·블라인드 인덱스·`rrn` 법적 근거·`RetentionPolicy`(딸린 데이터·`legal_hold`)·`PurgeLedger`(DB 밖)·`reapply-purges`, 데모 「수강 종료 3년 지난 수강생 파기 — 결제 기록은 법정 보관으로 남음, 파기 전 백업을 복원해도 재적용 뒤 다시 없음」 | K30, K15, K25 |
| K32 | 운영 템플릿: Dockerfile(`vendor/`만으로 설치)·compose(watchdog 포함)·`kit_check`(M0.1 시작 검사·바인딩·미확정 기록 계정 검사, `--health`)·백업/복원(`restore-check.sh` 순서 강제)·`kit_watchdog`, 데모를 빈 VM에 올려 워커 정지 알림까지 | K24, K15, K25, K31, X02, X04 |
| K33 | 데모 공개(D5): `demo.example.com`에 K32 묶음으로 배포. 완료 조건 — ① 가짜 데이터만: `DEMO_MODE=1`에서 `kit_check --demo`가 fake 아닌 어댑터(M0.1 `DEMO_MODE` 검사)·실 키·실 수신 번호가 하나라도 있으면 실패, 시드는 가상 이름·`010-0000-xxxx`·`example.com` 메일만, ② 초기화: 매일 04:00 KST에 DB·저장소를 시드 스냅숏으로 되돌리는 `global` 작업, 화면 머리띠에 다음 초기화 시각, ③ 악용 방지: 공용 체험 계정(역할별) 로그인만·가입·비밀번호 변경·OAuth 클라이언트 등록·CIMD 조회 끔(claude.ai 고정 클라이언트만 허용), IP당 쓰기 분당 30·업로드 1MB·하루 20개, 자유 입력 텍스트는 다른 방문자 화면에 노출 안 되게 세션별 임시 테넌트(2시간 만료, 시드 복제)로 분리, PDF 렌더링 분당 5, 발송·결제·AI는 fake라 외부 비용 0, `robots.txt` 차단·`noindex`, ④ 시험: 공개 주소에 대해 Playwright 시나리오 1·2·3·5·7 통과(시나리오 1은 공개 모드에서 「공용 관리자 체험 계정 로그인 → 역할이 관리자로 보임」으로 치환 — 소셜 로그인·역할 배정은 꺼져 있으므로 「소셜 로그인 버튼 없음·가입 거부」도 함께 확인), 쓰기 한도 초과 시 429, 다음 날 초기화 뒤 방문자 데이터 0, 실 수신 번호 판정은 `PhoneNumber`(M0.2 ⑥). | K32, K31, K29, K23 |

### 6.3b Django — M15 커머스 1판 (K33 뒤 — D9)

K26(결제)·사슬 Y·X가 끝난 뒤의 새 사슬이다. 한 줄로 돈다(「앞 티켓」은 실제 의존, 실행은 번호 순). 상품·옵션·재고·장바구니·주문만이고 쿠폰·배송비·구독·손님 장바구니·다통화·세금·포인트·리뷰는 없다(「다음 판」 — M15 절). Spring은 이 사슬에 없다.

공통 완료 조건(모든 C 티켓):

- 단위 시험 + 데모 시나리오 시험(7절 11번의 그 티켓 몫) + `spec/modules/commerce.md`·`spec/events.md`·벡터(`spec/vectors/commerce/`) 갱신. 기반만 있는 코드를 두지 않는다.
- **주문 상태는 전이표로만 바꾼다** — 상태를 쓰는 곳은 `StateMachine`(M0.2 ②) 한 군데이고, 전이표 시험(상태 여섯·간선 여섯 모두 성공·거부, 끝 상태 간선, `kinds` 빠짐없음)이 C01부터 있다. 전이표는 `spec/vectors/commerce/transitions.json`으로 내보낸다.
- 시험은 외부 계정 없이 `fake`(결제 `fake` 어댑터, 판매 채널 `fake`)로 돈다. 테넌트 격리(`tools/check_tenancy.py`)·목록 규약(K03)·오류 갈래(M0.2 ①)를 따르고, 마이그레이션이 있는 티켓은 되돌림(`migrate kit_commerce <이전>`) 시험이 있다.
- 경합·원자성 시험(동시 차감 등)은 PostgreSQL·MySQL에서 돌고 SQLite는 순차 시험만 돈다(M0.2 ②와 같은 꼴). 결제·취소·환불·이행이 겹치는 시험은 장벽으로 끼워 넣는 순서 시험이다(우연한 타이밍에 기대지 않는다).

| 티켓 | 조각 · 완료 조건 | 앞 티켓 |
|---|---|---|
| C01 | **끝에서 끝 한 줄**: `kit_commerce` 앱, `Product`·`Sku`(재고·`stock_revision` 칸)·`Order`(`payment_id`)·`OrderLine`(스냅숏)·`StockMovement`, 주문 전이표(상태 여섯·간선 여섯 — `pay`·`oversold`·`late_pay`·`cancel`·`fulfill`·`refund` 전부 선언, 시험은 전부, 연결은 `pay`만), 서비스 `create_order`(재고 확인만·서버 금액·**수량 양의 정수 강제·같은 SKU 줄 합산**), `resolve_order`, 구독자 `payments.payment.paid` → M9 `Payment` 읽기 전용 조회(테넌트 결속·`ord:` 아닌 결제 무시) → `pay`(결제 결속) + 차감. 완료: 데모에서 상품 하나(옵션 없음)를 주문 → fake 결제 완료 → 주문 `paid`·재고 감소·같은 결제 사건 재전달 시 재고 그대로, 수량 0·음수 거부·같은 SKU 두 줄은 한 줄로 합산 | K26, K04, Y05, Y17, X04 |
| C02 | 옵션·SKU: `OptionAxis`(상품당 최대 3)·`OptionValue`·SKU = 값 조합 하나(조합 유일 제약·옵션 없는 상품은 SKU 하나 자동)·상품 `active`/`archived`·상품 목록 `ListSpec`(검색·필터·정렬, `cost`는 `read_scope`). 완료: 옵션 있는 교재(축 둘)와 없는 문구를 데모에 시드하고 SKU별로 주문되며 비활성 SKU는 주문 거부 | C01 |
| C03 | 재고 기록·조정: `StockMovement` append-only(원인 `sale`·`adjust`·`restock`·`dedupe_key` 유일)·운영자 조정 서비스 함수(감사 `core.audit` — **환불 뒤 재고 복구도 이 조정으로**)·재고 음수 막는 조건부 UPDATE가 1차 보장이고 DB 제약(CHECK)은 2차 안전망(MySQL 하한 8.0.17 — 근거는 M15 「차감 방식」)·차감 한 곳(`stock >= 수량` 조건부 UPDATE, SKU id 순서, `stock_revision` +1)·교착·잠금 시간 초과는 재고 부족과 구별해 재시도. 완료: 동시 두 주문이 마지막 1개를 두고 경합해도 한쪽만 차감(PG·MySQL 시험), 교착을 일부러 만들어도(SKU 순서를 거꾸로 거는 두 트랜잭션) 재시도로 둘 다 끝나고 재고 부족과 구별됨(PG·MySQL), CHECK 시험은 MySQL 8.0.17 이상에서 돈다, 조정 이력이 목록에 남음 | C01 |
| C04 | 장바구니: `Cart`(로그인 사용자·테넌트당 하나, 유일 제약)·`CartLine`(SKU 유일)·담기·수량 변경·삭제·비우기·`checkout`(같은 `create_order`를 부르고 장바구니 비움은 주문 생성과 한 트랜잭션)·가격은 담을 때 저장하지 않고 주문 때 현재가. 완료: 담기 → 주문 생성 → 장바구니 빔, 타 사용자·타 테넌트 장바구니 접근 거부 | C02, C03 |
| C05 | 초과 판매·늦은 결제 → `refund_required` + 운영자 알림, M9 정책 훅(전액만·상태 문지기·결속 검사), 환불 완료 구독자: `oversold` 간선(결제 확정 때 조건부 UPDATE 0행 → **세이브포인트까지 롤백** → 주문 재검증 → `refund_required` + 운영자 알림(감사·운영 로그, 오류로 던지지 않음))·`late_pay`·추가 결제도 같은 알림 길(환불은 키트가 시작하지 않음 — 조율자 결정, 2판 리뷰로 범위 줄임)·**M9 `reconcile_refunds` 알림 조건 고침**(결제 상태와 무관하게 `unknown` 환불이 24시간 넘으면 운영 알림)·**M9에 환불 정책 훅을 더함**(`request_refund`의 `Payment` 잠금 뒤·`Refund(reserved)` 생성 앞, 멱등 재요청에는 불리지 않음. 키트 훅: `ord:` 결제만·전액만·결속 결제는 `paid`·`refund_required`일 때만 허용하고 결속 전·`fulfilled`·`refunded`는 PG 호출 전 거부·추가 결제는 전액이면 허용·`Order` 행 잠금 뒤 검사만)·구독자 `payments.refund.completed` → 결속 결제이고 완료 환불 합계 = 결제 금액일 때만 `paid`·`refund_required` → `refunded`(결속 아닌 결제·NULL `payment_id`·테넌트 불일치·`ord:` 아닌 결제는 주문 그대로)·재전달 멱등. 완료: 재고 1개에 두 주문 결제 → 뒤 주문 `refund_required`·알림 기록·`Refund` 행 0 → 운영자 환불(fake) 완료 → `refunded`, 재고는 앞 주문 몫만 줄어 있음; 둘째 SKU가 모자란 주문은 첫째 SKU 차감·`sale` 기록 0이고 전이·감사·`ProcessedEvent`는 함께 커밋; 결속 전 결제의 환불 요청 → 훅이 PG 호출 전 거부(`Refund` 행 0)·부분 환불 거부·같은 멱등 키 재요청에는 훅이 불리지 않음; 환불 `failed` → 주문 그대로·운영자가 다시 환불 가능; 환불 PG 성공 뒤 응답 유실 → 같은 멱등 키로 재요청해도 PG 취소 1회; 환불 완료 사건 재전달 → 재고 그대로; **M9 알림 조건 고침**(`paid` 결제의 `unknown` 환불도 24시간 뒤 운영 알림 — 이 시험 포함); 결속 아닌 결제의 환불 완료 → 주문 그대로 | C03, K26 |
| C06 | 취소·이행·조회: `cancel`(결제 대기만)·`fulfill`(운영자, `paid` → `fulfilled` — `Order` 행 잠금 안에서 결속 결제의 예약·요청 중·`unknown`·완료 환불을 잠금 읽기로 보고 있으면 거부)·`resolve_order`가 `pending_payment` 아닌 주문 거부·`late_pay`(취소 뒤 결제 성공 → `refund_required` + 운영자 알림, 재고 차감 없음 — 환불은 운영자가 M9 도구로 → `refunded`)·추가 결제(주문 결속 결제와 다른 결제 성공 → 주문 그대로·운영자 알림만)·이벤트 `commerce.order.created`·`paid`·`oversold`·`late_paid`·`fulfilled`·`cancelled`·`refunded`·주문 목록 `ListSpec`(내 주문·운영자 전체 — `read_scope`)·권한 스코프(K05). 완료: **결제 성공과 취소가 장벽으로 겹치는 경합 시험**(결제가 먼저면 `paid`·취소 거부, 취소가 먼저면 `late_pay` → `refund_required`·재고 그대로·알림 기록·결제가 조용히 삼켜지지 않음 → 운영자 환불(fake) → `refunded`), 같은 주문에 다른 결제 둘이 성공해도 주문·재고는 첫 결제 몫 그대로이고 둘째는 알림만, **`fulfill`과 환불 요청이 장벽으로 겹치는 경합 시험**(PG·MySQL — `fulfill`이 먼저 잠그면 환불은 PG 호출 전 거부·`Refund` 행 0, 환불 예약이 먼저 커밋되면 `fulfill` 거부), 환불 예약·요청 중·`unknown`·완료가 있는 주문의 이행 거부와 이행 뒤 환불 거부(PG 호출 전), 내 주문만 보임 | C05, K05 |
| C07 | 판매 채널: Slot `commerce.channel`(keyed·`per_tenant`, 어댑터 `fake`만)·`ChannelAdapter.push_stock(sku, stock, revision)`(멱등 키 = SKU id + `Sku.stock_revision`, 낮거나 같은 `revision`의 쓰기는 무시)·`ChannelSync`(상품·재고 변경 → Outbox → `push_product`·`push_stock`, 작업은 보낼 때 최신 재고·`revision`을 읽음, 실패는 재시도·미확정 갈래)·채널별 마지막 반영 기록. 완료는 **최종 효과**로 판정한다(호출 횟수는 세지 않는다): 상품·재고가 바뀌면 fake 채널에 최신 값이 남는다 / 응답 유실로 같은 작업이 재전달돼도 · 옛 재고 작업이 늦게 재시도돼도 채널에는 최신 재고가 남는다(낮은 `revision` 쓰기는 무시) / 채널 실패가 주문·결제를 막지 않음 / 실제 어댑터 없음 | C02, C03, Y04 |
| C08 | 데모·마무리·**판 올림**: 데모 화면(상품 목록·장바구니·주문·내 주문)과 `demo_seed` 상품, 7절 11번 E2E 시험 하나가 한 바퀴 통과, `kit_check`가 `commerce.channel` 바인딩·`ALLOW_FAKE`를 점검, `spec/modules/commerce.md` 최종 정리, `django/pyproject.toml` 0.7.8 → **0.8.0**, `django/CHANGELOG.md` 0.8.0 항목 | C04, C06, C07 |

### 6.3c Django — M16 문의함

K13(알림)·K15(예약 작업)·K30(접속기록)·K31(봉인·보관)이 끝난 뒤의 새 사슬이다. M15 사슬(6.3b)과는 의존이 없어 어느 쪽이 먼저여도 된다. 한 줄로 돈다(「앞 티켓」은 실제 의존, 실행은 번호 순). 문의 접수·봉인 저장·처리 표시·메일 답장·보관뿐이고 첨부·스레드·SLA·담당 배정·AI 분류·다국어는 없다(M16 「범위 밖」). Spring 은 이 사슬에 없다.

공통 완료 조건(모든 Q 티켓):

- 단위 시험(`django/tests/inquiry/`) + 데모 시나리오 시험(7절 12번의 그 티켓 몫) + `spec/modules/inquiry.md`·`spec/events.md`·벡터(`spec/vectors/inquiry/`) 갱신. 기반만 있는 코드를 두지 않는다.
- **입구마다 시험** — 그 티켓이 건드린 규칙을 M16 「입구 표」의 입구마다 성공·거부로 시험한다(그 티켓에 없는 입구는 「해당 없음 — <티켓>」). 한 입구에서만 시험한 규칙은 완료가 아니다.
- **상태는 전이표로만 바꾼다**(M0.2 ②) — 전이표 시험이 Q01 부터 있다. 테넌트 격리(`tools/check_tenancy.py`)·목록 규약(K03)·오류 갈래(M0.2 ①)를 따르고, 마이그레이션이 있는 티켓은 되돌림(`migrate kit_inquiry <이전>`) 시험이 있다.
- 시험은 외부 계정 없이 `fake`(notify fake)로 돈다. 경합 시험(한도 카운터·`answer`/`close` 겹침)은 PostgreSQL·MySQL 에서 돌고 SQLite 는 순차 시험만 돈다. 시험 하나 CPU 1.0초 안.

| 티켓 | 조각 · 완료 조건 | 앞 티켓 |
|---|---|---|
| Q01 | **끝에서 끝 한 줄**: `kit_inquiry` 앱, `Inquiry`(`TenantScoped`, 이름·이메일·전화·본문 `EncryptedField` 처음부터 — 일반 `raise` 동작, `kind`·`status`·`received_at`)·전이표 선언(상태 셋·간선 둘 — 시험은 전부, 연결은 접수의 시작 상태 `open` 만)·서비스 `submit`(검증·저장·감사 `inquiry.submitted`; `ip` 인자는 받되 한도는 Q03)·`POST /kit/inquiry/submit/`(익명 허용·세션 CSRF)·관리 목록 `GET /kit/inquiry/`(`ListSpec`, 스코프 `inquiry.read`·`inquiry.read_contact`, 이름·연락처·본문은 `pii` 마스킹, 본문 검색 없음). 완료: 데모에서 익명이 문의 하나를 접수 → DB 열에는 `enc1:` 암호문이고 이름·이메일·전화·본문 원문이 어느 열에도 없다 → 관리자 목록에 마스킹 값(본문 포함)으로 보인다 · `inquiry.read` 없으면 403 · `read_contact` 없으면 이름·연락처 필드가 빠진다(검색·필터에서도) · 이름·이메일·전화·연락처 원문·본문으로 검색·필터·정렬하면 400(본문 `q` 도) · 다른 테넌트에서는 0건 · 입력 오류(이름·연락처·본문·`kind`)는 `Rejected`(본문 길이는 봉인 전 평문으로 검사) | K31, K30, K05, K03, K04, Y05 |
| Q02 | 복호 실패를 견디는 봉인 필드(M13로 올림): `EncryptedField(on_failure="unreadable")`·`Unreadable`(원본 암호문을 들고 있다가 `get_prep_value`·`value_to_string`·`to_python` 이 보존한다)·`BlindIndexField` 짝 건너뜀·`kit_privacy rotate` 건너뛰고 건수 보고·출력은 표지 `[unreadable]`·운영 로그는 요청당 한 번·`reveal` 은 `NeedsHuman`, `Inquiry` 의 이름·이메일·전화·본문에 켠다. 완료: 운영 키 묶음에서 키 하나를 빼면 목록이 500 없이 나머지 필드·행은 보이고 그 필드만 표지(본문 열도 같다 — 키를 빼면 본문만 표지, `reveal` 은 `NeedsHuman`) · 그 행을 `Inquiry.save()` 로 다시 저장해도 암호문 바이트가 그대로 · 복구 키를 적재하면 다시 읽힘 · 새 값을 대입하면 정상 봉인 · 표지가 마스킹·내보내기·`ListSpec`·감사 diff·알림 `vars` 로 원문처럼 흘러가지 않음 · **키 없는 상태에서 `dumpdata` → `loaddata` → 키 복구 뒤 원문 복호 왕복**(암호문 바이트 보존, 출력에 `[unreadable]` 이 섞이지 않음, `to_python` 이 오류를 올리지 않음) · 기본 `raise` 열(웹훅 비밀)은 그대로 `DecryptionFailed` · 입구마다(HTTP 목록·상세·admin·MCP 목록 도구·`reveal`) 성공·거부 | Q01 |
| Q03 | 스팸 제한: honeypot·`SubmitAttempt`(`TenantScoped`, 키 `IP 해시:창`, 원자 증가 — 예제 `public/limits.py` 를 본체로 올림, 예제 쪽은 그대로)·`INQUIRY["LIMIT"]`(창·횟수)·IP 해석은 `audit.ip.client_ip`(`TRUSTED_PROXIES`)·접수 트랜잭션 앞 자동 커밋으로 셈(바깥 `atomic` 안 호출은 `KitConfigError`, 시험 설정만 `ALLOW_ATOMIC`)·`Transient` 429 `rate_limited` + `Retry-After`·만료 정리 주기 작업 `inquiry.attempts.purge`. 완료: 같은 IP 가 기본 15분 5회를 넘기면 429 + `Retry-After`, 다른 IP·다른 테넌트는 영향 없음, 창이 지나면 다시 허용(`FixedClock`) · 신뢰 프록시 밖의 `X-Forwarded-For` 위조로는 우회 못 함, `TRUSTED_PROXIES` 안이면 그 값으로 셈 · `SubmitAttempt`·로그·오류에 원본 IP 가 없음(해시만) — 접수 감사의 IP 는 audit `IP_STORAGE` 를 따름(`raw` 면 원본·`hash` 면 해시, 모듈이 덮지 않음) · 입력 오류로 접수가 롤백돼도 시도는 셈 · **바깥 `atomic` 안에서 `submit` 을 부르면 `KitConfigError`(시도 0 변화), 바깥 `atomic` 밖(autocommit)에서는 접수가 롤백돼도 시도가 남음**(`transaction=True`, `ALLOW_ATOMIC=False`) · HTTP 뷰는 `ATOMIC_REQUESTS=True` 앱에서도 429 가 시도를 남김 · honeypot 채움 → 저장 0·감사 0·정상과 같은 응답, 횟수엔 셈 · `submit` 직접 호출도 같은 한도(`ip` 필수·빈 값은 `unknown` 한 칸) · 동시 경합에서 한도를 넘어 통과하는 접수 0(PG·MySQL) | Q01, K15, K04 |
| Q04 | 처리 표시·닫기·사건: 전이 `answer`·`close` 연결(조건부 UPDATE, `answered_at`·`closed_at`·`handled_by`)·서비스 `answer`·`close`·`POST /kit/inquiry/<id>/answer`·`close`(스코프 `inquiry.handle`)·사건 `inquiry.inquiry.received`·`answered`·`closed`(M0.2 ⑤ `emit`, payload id 만)·감사. 완료: 접수 → 사건 하나(구독자 재전달에도 효과 한 번) → `answer` → `answered`·시각·처리자 → `close` → `closed` · `closed` 에 `answer`·`close` 는 `Conflict`(`IllegalTransition`) · 두 연결이 같은 행에 `answer`·`close` 를 겹치면 (`answer` 성공 + `close` 성공) 또는 (`close` 성공 + `answer` `Conflict`) 둘 중 하나이고 최종은 `closed`·같은 간선 이중 성공 0·둘 다 실패 0(PG·MySQL) · 스코프 없으면 403 · 남의 테넌트 문의는 `NotFound` · 사건 payload 에 이름·연락처·본문이 없음 · 앱이 구독자를 달아 다른 곳으로 넘기는 시험용 구독자(앱 A 꼴)가 사건과 `privacy.reveal` 로 원문을 받는다(접속기록 `reveal`) | Q01, Y17 |
| Q05 | 접수 알림·메일 답장(M6 notify): 접수 사건 구독자가 `INQUIRY["NOTIFY"]`(템플릿 키·받는 이)로 직원에게 `notify.send`(제목·본문·`vars` 에 개인정보 없음), 서비스 `reply`(권한·테넌트 → **완료 기록 확인(결속: 테넌트·`related`·수신자·`vars`)** → 상태 → `notify.send(<REPLY_TEMPLATE>, to=복호한 이메일, related=문의, idempotency_key=inquiry.reply:<문의 id>:<호출자 키>)` + `answer` 간선 + `reply_message_id` 를 **한 savepoint 에서 — 조건부 UPDATE 0행이면 savepoint 를 롤백해 이번 호출의 Message·Outbox 를 지운 뒤 이미 성공한 다른 호출의 기록(`reply_message_id` 가 가리키는 Message)만 재조회**)·`reply_status` 파생 칸(관리 목록·상세·admin·필터)·실패 메일 재전송(새 키)·`POST /kit/inquiry/<id>/reply`·notify 없으면 `reply` 501. 완료: 접수 → fake 채널에 알림 1건, 제목·본문·`vars` 를 모든 접수 필드(이름·이메일·전화·본문 조각)와 대조해 하나도 없음 · 알림 어댑터가 실패해도 접수는 성공하고 구독 행이 재시도·`dead` 로 간다(접수 행·사건은 그대로) · `reply` → fake 메일 1통·문의 `answered`·`reply_message_id` 가 그 메일, 같은 `idempotency_key` 재요청도 1통 · **커밋 직후 응답이 유실된 뒤 같은 키로 재호출 → 문의가 이미 `answered` 여도 `Conflict` 아니고 앞 `Message` 를 돌려줌(메일 1통·전이 1회)** · **서로 다른 두 문의에 같은 외부 키 → 각자 메일 1통씩(notify 키에 문의 id 가 들어 있음)이고 서로의 `Message` 를 돌려받지 않음** · **모듈 밖이 같은 notify 키를 다른 `related` 로 먼저 써 둔 경우·같은 키에 다른 본문 → `Conflict` 이고 메일·전이 0** · 이메일 없는 문의의 `reply` 는 `Rejected` 이고 상태 그대로(`answer` 만 됨) · `closed` 문의의 `reply` 는 `Conflict` · **`answered`(메일 영구 실패 — fake 채널이 `failed`) 는 `reply_status` 가 실패로 보이고 필터에 잡히며, 새 키로 `reply` 하면 새 메일 1통·`reply_message_id` 가 새 메일·옛 `Message` 는 남음, 같은 새 키 재호출은 1통** · **경합 시험 셋(두 연결·PG·MySQL, 각각 커밋된 메일 수와 `reply_message_id` 결속을 단언)**: ⓐ `reply` 대 `close` — `reply` 가 `open` 을 확인하고 Message 를 만든 사이 `close` 가 먼저 커밋되게 겹치면 `reply` 는 `Conflict`·커밋된 답장 메일(Message·Outbox) 0·문의 `closed`·`reply_message_id` 비어 있음, 반대로 `reply` 가 먼저 커밋되면 메일 1통·`reply_message_id` = 그 Message 이고 `close` 도 성공 ⓑ 서로 다른 키의 `reply` 대 `reply`(같은 `open` 문의) — 하나만 성공, 그 문의에 `related` 가 걸린 답장 Message 는 정확히 1건·`reply_message_id` = 승자 Message·패자 `Conflict` 이고 패자 키의 Message·Outbox 는 없음 ⓒ 실패한 메일의 동시 재전송(서로 다른 새 키) — 하나만 성공, 새 Message 는 승자 1건만 커밋(옛 failed 메일 포함 총 2건)·`reply_message_id` = 승자·패자 `Conflict`·패자 키의 Message·Outbox 없음 · **`unknown` 메일에 새 키 `reply` → `NeedsHuman`(메일 0)·`accepted`·`delivered`·`queued` 메일에 새 키 `reply` → `Conflict`** · 복호 실패한 이메일로의 `reply` 는 `NeedsHuman`(메일 0) · notify 를 빼고 `reply` → 501, `answer`·`close` 는 됨 | Q04, K13 |
| Q06 | 관리 화면·열람 기록·보관: Django admin(`ReadOnlyAdmin` 바탕 — 목록·필터 `status`·`kind`·`reply_status`·접수 기간·`answer`·`close` 액션, 마스킹한 표시 칸만, 추가·수정·삭제 권한 없음, 스코프 검사 — `request.user` → `Principal` 스코프 산출을 한 곳에 두고 연락처 칸은 칸마다 `inquiry.read_contact` 를 본다)·`AccessLog` 를 모든 입구에 건다(HTTP 목록·상세 `view`, 처리 `update`, admin 목록·상세 `view`·액션 `update`, `reveal`)·`RetentionPolicy("inquiry.keep")`(기본 1년, `subject_links` 로 notify 메시지 + **앱이 `subject_links` 확장 지점에 파기 연결을 더하는 길**)·앱의 MCP 도구(`ModelToolset` — 읽기는 `ListSpec`, 처리는 `answer`·`close`)가 같은 규칙을 지나는 시험. 완료: 입구 표의 입구마다 열람 기록이 한 줄씩(목록 `count`·상세 `target_id`, 원문 없음) · 스코프 없는 staff 의 admin 거부 · `inquiry.read_contact` 없는 staff 의 admin 에는 연락처 칸이 없음 · admin 에 암호문·원문·추가·수정 없음, 본문 포함 `search_fields`·`list_filter`·`ordering`·내보내기에 봉인 열 없음(본문 평문이 어느 입구에도 나가지 않음) · 접속기록 사슬 검증 통과(`kit_privacy verify`) · 1년 지난 문의만 파기되고 딸린 notify 메시지까지 파기, 감사·접속기록에 개인정보 없음, `PurgeLedger` 기록 · **앱이 더한 파기 연결(시험용 사본 표)의 행도 같이 파기되고 원장에 연결 종류별 건수가 남음, 연결을 안 더한 사본은 남는다는 것을 보이는 대조 시험** · 앱의 MCP 도구도 마스킹·`inquiry.read` 스코프·접속기록을 지남 | Q04, Q05, K30, K31 |
| Q07 | 앱 이전 길: `Inquiry.external_ref`(null 허용, (테넌트, `external_ref`) 유일)·`ImportedInquiry`·`import_record(principal, record)`(`inquiry.import` 스코프, 사건·알림·한도 없음, 주어진 시각·상태를 그대로, 감사 `inquiry.imported`·접속기록 `import`)·앱 쪽 일회 명령 견본(`example/` — 옛 평문 표 → `import_record`)·`spec/modules/inquiry.md` 「앱 이전 길」. 완료: 평문 열(이름·이메일·전화·본문)이 있는 옛 문의 표를 데모에 두고 명령을 돌리면 새 표는 이름·이메일·전화·본문 모두 암호문이고(평문 본문이 새 표 어느 열에도 없음) 시각·`kind`·처리 상태(`handled_at` 있으면 `answered`)가 그대로 · 명령을 두 번 돌려도 행 수가 같음(`external_ref`) · 사건·알림 0 · `inquiry.import` 없으면 403 · 이전한 행도 목록·열람 기록·보관 규칙을 똑같이 지남 · 가져오기 검사 — 옛 값의 종류가 `KINDS` 에 없음·형식 불량 이메일·전화·본문 길이 초과·`answered_at` 없는 `answered`·`closed_at < received_at`·미래 `received_at`·`open` 인데 `answered_at` 있음은 각각 그 행만 `Rejected`(보정·저장 없음)로 보고하고 나머지는 계속 | Q06 |
| Q08 | 데모·마무리·**판 올림**: 데모 화면(문의 접수 폼 + honeypot 칸·관리 목록·처리 표시·답장)과 7절 12번 E2E 시험 하나가 한 바퀴 통과(예제 `booking/inquiries.py` 의 AI 초안 → 다른 직원 승인 → 메일 답장 흐름이 새 모듈의 `reply` 를 부르는 얇은 어댑터로 얹힌다 — 예제의 AI 흐름은 그대로이고 모듈은 AI 를 모른다), **예제 어댑터가 `AiRun`·`Proposal` 사본에 대한 파기 연결을 `subject_links` 에 더한다(파기 시험이 본문·초안이 든 `AiRun` 입력·출력과 `Proposal.payload`·`draft_text` 까지 지워졌는지 대조)**, `kit_check` 가 `INQUIRY` 설정(`KINDS`·`LIMIT` 값 범위·`NOTIFY`·`REPLY_TEMPLATE` 템플릿이 있는지·봉인 키 설정)을 점검하고 `LIMIT.ALLOW_ATOMIC` 이 운영에서 `True` 면 오류, `TRUSTED_PROXIES` 가 비어 있으면 「프록시 뒤라면 모든 방문자가 한 IP 로 셈된다」 경고(오류 아님)를 낸다, `spec/modules/inquiry.md` 최종 정리, `django/CHANGELOG.md` M16 항목(판 올림은 조율자 지시 — 이 티켓은 `pyproject.toml` 판을 올리지 않는다) | Q02, Q03, Q07 |

### 6.3c Django — M17 사용량·한도 (K33·K18 뒤 — D11)

새 사슬이다. 한 줄로 돈다(「앞 티켓」은 실제 의존, 실행은 번호 순 — `ai/`·`usage/` 같은 파일을 많이 만진다). 사용량 기록·한도·예약/정산·ai 월 예산 합침·단가 대조까지이고 청구서·결제 연동·대시보드 화면·사용자별 요금제·실시간 환율·새 알림 채널은 없다(M17 「범위 밖」). Spring은 이 사슬에 없다. **U05 와 U06 은 같은 판으로만 나간다** — U05 만 나간 판은 옛 칸이 남은 채 데이터를 옮기지 않는다.

공통 완료 조건(모든 U 티켓):

- 단위 시험(`django/tests/usage/` — ai 쪽을 고치는 티켓의 시험은 기존 `django/tests/ai/`) + 데모 시나리오 시험(7절 13번의 그 티켓 몫, `django/example/tests/`) + `spec/modules/usage.md`·`spec/events.md`·벡터(`spec/vectors/usage/`) 갱신. 기반만 있는 코드를 두지 않는다.
- **입구마다 시험** — 그 티켓이 건드린 규칙을 M17 입구 표의 입구마다 성공·초과 하나씩. 그 티켓에 없는 입구는 표에 「해당 없음 — <티켓>」.
- 시험은 외부 계정 없이 `fake` 어댑터로 돈다. 테넌트 격리(`tools/check_tenancy.py`)·목록 규약(K03)·오류 갈래(M0.2 ①)를 따르고, 마이그레이션이 있는 티켓은 되돌림(`migrate kit_usage <이전>`·`migrate kit_ai <이전>`) 시험이 있다.
- 경합·원자성 시험(동시 더하기·동시 예약 등)은 PostgreSQL·MySQL에서 돌고 SQLite는 순차 시험만 돈다(M0.2 ②와 같은 꼴). 장벽으로 끼워 넣는 순서 시험이고 우연한 타이밍에 기대지 않는다.
- 시험 하나 CPU 1.0초 안(저장소 시험 시간 한도). 시각은 코어 `Clock`·시험용 시계로 당기고 `sleep` 하지 않는다.

| 티켓 | 조각 · 완료 조건 | 앞 티켓 |
|---|---|---|
| U01 | **끝에서 끝 한 줄**: `kit_usage` 앱·`UsageBucket`·`UsageCounter`·`USAGE` 설정(`TZ`·`PRICES`·`RULES`)·단가 `price()`(모르는 모델은 `None`)·`record`(일 버킷에 원자 더하기 — 갱신 → 삽입 → 갱신)·규칙 하나(요청 수·일·hard, 선언 검사 `kit_usage.E001`)·`check`·`UsageLimitExceeded`(429 + `Retry-After`)·`@usage_limited`. 완료: 데모에서 `record` 한 번 → 오늘(KST) 일 버킷에 요청 1·토큰·비용(USD)이 더해지고, 하루 한도를 넘기는 호출은 429 + `Retry-After`(창 끝까지 올림 초)이며 다른 테넌트는 통과(`record` 자체는 막히지 않는다 — 관측 전용), 모르는 모델은 비용 0 이 아니라 `unpriced_requests` 1, 같은 키에 동시 20회 `record` → 합 20(PG·MySQL) | K05, Y01, X01 |
| U02 | 창·입구: 분·월·누적 창과 KST 경계 벡터(분 창은 요청 수만 — 선언 검사)·범위 `tenant`·`subject`·`call_type`·`model`·`key:<이름>`(`limit_keys`, 빠지면 `limit_key_missing` 닫힘)·`call_types`·`models` 글롭·HTTP 미들웨어 `UsageGuardMiddleware`(경로 표, IP 는 신뢰 프록시 규칙으로만)·MCP 도구 데코레이터·여러 카운터를 한 `atomic` 에서 순서대로 올리고 통째 롤백·캐시 길(`REQUESTS_BACKEND="cache"`·`KitCache`·`E002` — 캐시 오류 때 DB 대체 없이 hard 는 503 `usage_unavailable`·soft 는 통과)·요청 수 규칙의 소비 입구 `entry`(`http`·`call` — 입구마다 자기 `entry` 규칙만 소비). 완료: 데모 채팅 경로가 방문자 분당 3·테넌트 분당 10 규칙으로 네 번째 호출부터 429, 날 `X-Forwarded-For` 무시, 카운터 하나만 막혀도 앞서 올린 카운터는 롤백(PG·MySQL 동시 시험), 캐시 길은 거절된 시도도 세고, 캐시 오류에는 hard 규칙이 503 `usage_unavailable` + `Retry-After: 1`(DB 쪽 롤백·DB 대체 없음)·soft 규칙은 통과, soft 는 캐시 길에서도 429 없고 경보는 창마다 한 번, `entry` 시험 — 같은 규칙·다른 `call_type` 범위는 카운터가 따로, `http` 규칙이 센 요청 안에서 LLM 호출 둘 → `call` 규칙 2·`http` 규칙 1, `call_types` 제한 없는 `scope=call_type` 규칙 | U01 |
| U03 | 테넌트별 값·경보·조회: `UsageLimit`(행 잠금·`version`)·`set_limit`(`usage.manage` — 세션·OAuth 사람만, AI·MCP·작업 주체 거부, 감사 한 행)·읽기 순서(테넌트 → 설정 → 코드)·soft 경보(창마다 한 번, 신호 `usage.limit.warned`)·스코프 `usage.*` 등록·`GET /kit/usage/summary`(`ListSpec`·`group_by`·`unpriced_requests`·표시 환산 `*_krw`)·`GET`·`PUT /kit/usage/limits`·`kit_usage limit set`. 완료: 데모 관리자가 테넌트 A 값을 올리면 A 만 통과(B 는 그대로 429)하고 다음 호출부터 적용·감사 한 행, AI 주체의 쓰기는 거부, soft 는 어느 길에서도 막지 않고(429 없음) 창마다 경보 한 번, 집계가 용도·모델·날짜로 묶이고 단가 없는 호출 수가 그대로 나옴 | U01, K03, K04 |
| U04 | 예약·정산·정리: `UsageReservation`(전이표 `open → settled·released·expired`)·`reserve`·`settle`·`release`(`charge_reserved`)·조건부 UPDATE 로 넘침 없음·`amounts`·`bucket_date`·`holds`(규칙이 없어도 예약 행은 생김)·단가 없는 모델의 비용 hard `reserve` 는 설정 오류 `UnpricedModel`·교착은 모듈 안 재시도 없이 `Transient`·`expire`·`prune`·카운터와 열린 예약 대조 알림·주기 작업 `usage.expire`·`usage.prune`·`kit_usage expire`·`prune`·동기 신호 `usage.reservation.expired`·바깥 `atomic` 안 `reserve` 는 `KitConfigError`. 완료: 한도 직전에서 동시 예약 10건 → 합이 한도를 넘는 예약 0(PG·MySQL 장벽), 같은 예약을 두 번 정산하면 둘째는 `False`·카운터 그대로, 만료 뒤 늦은 정산 `False`, 응답 잃은 호출은 예약액으로 확정돼 `estimated_cost_usd` 에 쌓이고 규칙 없는 예약도 만료 때 귀속대로 쌓임, `reserve` 만 바깥 `atomic` 금지(`record`·`settle` 은 허용)·교착(MySQL) 시 모듈 안 재시도 0, 데모에서 정산 안 한 예약이 만료 작업으로 확정 | U03, Y05, K15 |
| U05 | **ai 합침(코드)**: `kit_ai.0006_usage_link`(`AiRun.cost_usd`·`usage_reservation`)·ai 가 `reserve`/`settle`/`release` 를 부름(제공자 `complete` 앞)·규칙 `ai.monthly.cost` 코드 선언·`AiBudgetExceeded` 가 `UsageLimitExceeded` 하위·`budget_exceeded` 행·`usage.reservation.expired` 구독(예약 행 → `AiRun` 잠금 순서)·`GET /kit/ai/budget` 새 필드·옛 설정 키 점검 `kit_ai.E301`·사용량 앱 없음 `kit_ai.E302`·`AI["PRICES"]` → `USAGE["PRICES"]`·`ai.settle_stale` 제거·ai 의 `reserve` 호출이 바깥 `atomic` 안이 아님을 확인. 완료: 기존 ai 시험(한도·정산·미정산 정리 포함)이 새 길로 그대로 통과(`django/tests/ai/`), 한도 직전 동시 호출 10건에서 넘침 0, 미들웨어가 센 요청 안에서 ai 호출 두 번 → `ai.*` 요청 규칙 2 소비, 데모 `summary.daily` 가 월 한도를 넘으면 `budget_exceeded` + 429(호출 0), 대체 모델은 새 예약, 응답 잃은 호출은 예약액 확정 | U04, K18, Y14 |
| U06 | **ai 데이터 이전(마이그레이션)**: `kit_ai.0007_usage_from_ai`(KRW → USD — **멈춘 배포 전용**: 옛 pending 예약·기존 대상 카운터·옛 쓰기 흔적이 있으면 쓰기 전에 멈춤, 비율은 이전 상태 행 `UsageMigration` 에 저장해 재개·되돌림이 저장된 비율만 씀, 비율 출처·행 있고 비율 없으면 중단·이어 돌리기·되돌리기)·`kit_ai.0008_drop_krw`(가드 + 옛 칸·표 제거)·`USAGE["MIGRATE_KRW_PER_USD"]`(M5 「M17 합침」). 완료: `django/tests/ai/test_usage_migration.py` 가 PostgreSQL·MySQL·SQLite 에서 M5 표의 시험 ⓐ–ⓖ(이전·비율 없음 중단·옛 pending 중단·기존 카운터 중단·저장된 비율과 설정이 다르면 중단·이어 돌리기·0008 직전 지문 검사·되돌림·다시 앞으로(행당 최대 1 마이크로달러 올림)·`kit_usage` 가 `kit_ai` 에 기대지 않음, 지문 불일치 뒤 `aborted` 로 멈추고 재실행도 멈춤 — 복구는 쓰기를 멈춘 뒤 뜬 덤프가 기준)를 돌고, 데모 몫은 옛 원화 모양 시드를 이전한 뒤 같은 달 합이 USD 로 맞음 | U05 |
| U07 | 단가 대조·다시 계산·어댑터·이식: `kit_usage prices-diff`(Slot `usage.price_source` — litellm·fake, 표를 고치지 않음, `--check`)·`kit_usage recompute`(기본 dry-run, `--apply` — 카운터는 건드리지 않고 수입 행은 건너뜀)·Slot `usage.exporter`(langfuse = Outbox 로 push, prometheus = `GET /kit/usage/metrics` pull, fake)·`usage.import_buckets`(들어온 행은 `source="import"`·`complete` 표시, `recompute` 는 건너뜀)·extras `[usage]`. 완료: 어댑터 없이 모듈이 뜸, fake 원천으로 없음·다름·우리만 있음을 찍고 표는 그대로, `recompute` dry-run 은 쓰기 0·`--apply` 뒤에도 `estimated_cost_usd`·토큰·요청 수 불변·읽은 뒤 `record` 가 더한 버킷은 덮지 않고 보고, 카운터는 불변이고 수입 행(`cost_usd=10`·토큰 0)은 `recompute` 뒤에도 그대로, langfuse fake 가 Outbox 로 받고 바깥 실패가 기록을 막지 않음, `import_buckets` 는 이미 있는 키가 하나라도 있으면 `Conflict` 로 통째 취소 | U04, U03, Y17 |
| U08 | 데모·마무리: 7절 13번 E2E 시험 하나가 한 바퀴 통과, `demo_seed` 사용량 데이터, `kit_check` 가 `usage.*` 바인딩·`ALLOW_FAKE`·점검 `E001`–`E003` 확인, 입구 표 AST 시험(kit 안 `complete` 호출은 `ai/service.py` 한 곳), `spec/modules/usage.md` 최종 정리, `django/CHANGELOG.md` 새 항목 — 「올릴 때」에 앱이 해야 할 것(`INSTALLED_APPS` 에 `sandcorp_kit.usage`·`SANDCORP_KIT["USAGE"]` 설정·옛 ai 설정 키 이전·`USAGE["MIGRATE_KRW_PER_USD"]` 를 정한 뒤 `migrate`·원화 표시가 필요하면 `DISPLAY_KRW_PER_USD`·분 창 캐시 길을 쓰면 상태 백엔드 redis·주기 작업 등록)과 배포 순서(옛 쓰기 중지(ai 호출·`ai.settle_stale` 워커 포함) → 옛 pending `AiRun` 배출 → 쓰기 정지 유지 → DB 덤프 → `migrate` → 새 코드 기동; 옛 코드가 도는 채로 `migrate` 하는 롤링 배포는 지원하지 않음)와 한 줄 「판 올림은 조율자 지시」(`django/pyproject.toml` 의 `version` 은 이 티켓에서 바꾸지 않는다) | U02, U06, U07 |

### 6.3d Django — M18 slack

새 사슬이다(M16·M17 과 의존이 없어 어느 쪽이 먼저여도 된다). 한 줄로 돈다(「앞 티켓」은 실제 의존, 실행은 번호 순). 접두어는 **H**(기존 B·C·D·F·K·L·M·Q·S·U·X·Y 와 겹치지 않는다). 설치·서명·테넌트 결정·사람 잇기·카드·토큰 무효 표시뿐이고 slash command·대화 봇·모달·Enterprise Grid·사용자 토큰·Spring 은 없다(M18 「범위 밖」).

공통 완료 조건(모든 H 티켓):

- 단위 시험(`django/tests/slack/`) + 데모 시나리오 시험(7절 14번의 그 티켓 몫, `django/example/tests/`) + `spec/modules/slack.md`·벡터(`spec/vectors/slack/`) 갱신. 기반만 있는 코드를 두지 않는다.
- **입구마다 시험** — 건드린 규칙(서명·테넌트 결정·재전송 막기·사람 잇기·토큰 무효 표시)을 slack.md 「입구 표」의 입구마다 성공·거부로 시험한다(그 티켓에 없는 입구는 「해당 없음 — <티켓>」).
- 상태는 전이표로만 바꾼다(M0.2 ②). 테넌트 격리(`tools/check_tenancy.py`)·오류 갈래(M0.2 ①)를 따르고, 마이그레이션이 있는 티켓은 되돌림(`migrate kit_slack <이전>`) 시험이 있다.
- 시험은 외부 계정 없이 fake 어댑터(`slack.api`)로 돈다 — 실제 Slack 처럼 조건부로 답한다. 시험 하나 CPU 1.0초 안, 시각은 `FixedClock`, `sleep` 없음.

| 티켓 | 조각 · 완료 조건 | 앞 티켓 |
|---|---|---|
| H01 | **끝에서 끝 한 줄**: `kit_slack` 앱·`SlackInstallation`(`connected` 만·봇 토큰 `EncryptedField`·`live_team_id`)·서비스 `store_installation`·Slot `slack.api`+`fake`(`post_message`·`update_message`·`users_info`)·`SlackClient`·v0 서명·5분 창 검사·`POST /kit/slack/interactivity/`·`SlackCard`·`register_card_kind`·Outbox `slack.interaction`(키 `team_id:trigger_id`)·맞는 한 명 길의 사람 잇기·`slack.card.draw`(순번). 완료: 데모에서 서명된 `block_actions` 하나 → team.id 로 테넌트 결정 → 200 빈 본문 → Outbox 한 줄 → 워커가 등록한 처리기 호출 → fake `chat.update` 한 번·`last_state`. 서명 맞음·틀림·시각 밖과 같은 요청 두 번(처리기 한 번)·다른 team 거부 시험 | — |
| H02 | 설치(OAuth v2): `SlackInstallState`·`POST /kit/slack/install/`·콜백(`cancelled`·`state_mismatch`·`team_taken`·`slack_error`·`already_connected`)·state 서명·1회·시작한 사람 결속·`status` 전이표(`disconnect`)·`POST /kit/slack/disconnect/`·스코프 `slack.manage`·감사. 완료: fake OAuth 로 연결 → 설치 줄(토큰은 암호문)·다른 테넌트에 연결된 team 은 `team_taken`·이 테넌트에 다른 team 이 연결돼 있으면 `already_connected`(테넌트당 살아 있는 설치 하나)·state 재사용·다른 사람·기한 지남은 거부 | H01 |
| H03 | 사람 잇기 거부와 응답: `wrong_team`·`guest`(`is_restricted`·`is_ultra_restricted`)·`no_member`·`ambiguous`·`post_ephemeral`·보안 기록 `slack.link_denied`·2시간 지난 카드 「웹에서 여세요」·앱 처리기 오류를 본인에게만. 완료: 거부마다 처리기 0회·ephemeral 만·보이는 글이 계정 유무를 드러내지 않음 | H01 |
| H04 | 보내기·채널: `post_card`(Outbox `slack.card.post`, 키 `slack.post:<card id>` 로 Outbox 행 하나)·`redraw`·옛 `seq` 건너뜀·재시도 표(`Transient` → 8번째 `dead`, `Rejected` 곧바로 `dead`)·`channel_not_found`·`not_in_channel` 처리·`refresh_channels`·`GET /kit/slack/channels/`·스코프 `slack.read`. 완료: 카드 게시 → 일시 오류 두 번 뒤 성공 → 상태 바뀜 → 현재 상태로 다시 그림, 늦게 도는 옛 그리기는 건너뜀 | H01 |
| H05 | 토큰 무효·앱 제거: 전이 `mark_invalid`·`reconnect`·`SlackClient` 의 `invalid_auth` 처리·보내기 멈춤·`POST /kit/slack/events/`(서명 같음·`url_verification`·`app_uninstalled`·`tokens_revoked`)·같은 테넌트 재설치 → 연결됨. 완료: `invalid_auth` 한 번에 `needs_reconnect`·이후 보내기 `dead`·채널 설정 그대로·사건 재전송은 한 번만 | H02·H04 |
| H06 | 입구·데모·마무리·**판 올림**: 입구 표 시험(규칙 × 입구 성공·거부 한 표, `SlackClient` 밖 어댑터 호출 AST 시험)·admin(읽기 전용 + `disconnect`)·`kit_slack status·disconnect`·`kit_check` `E001`·`E002`·`demo_seed`·7절 14번 E2E 한 바퀴·`spec/modules/slack.md` 최종·`django/CHANGELOG.md` 새 항목(「올릴 때」: `INSTALLED_APPS`·`SLACK` 설정·extras `slack`·`migrate`·Slack 앱 쪽 주소 셋). **판 올림은 조율자 지시** | H03·H05 |

### 6.3e Django — M19 mailbox

새 사슬이다(slack·M16·M17 과 의존이 없어 어느 쪽이 먼저여도 된다). 한 줄로 돈다(「앞 티켓」은 실제 의존, 실행은 번호 순). 접두어는 **G**(기존 B·C·D·F·H·K·L·M·Q·S·T·U·X·Y 와 겹치지 않는다). 연결·토큰·공급자 호출뿐이고 푸시·Gmail 받기·개인 Microsoft 계정·공유 사서함·앱 전용 권한·메일함 쓰기·Spring 은 없다(M19 「범위 밖」).

공통 완료 조건(모든 G 티켓):

- 단위 시험(`django/tests/mailbox/`) + 데모 시나리오 시험(7절 15번의 그 티켓 몫, `django/example/tests/`) + `spec/modules/mailbox.md`·벡터(`spec/vectors/mailbox/recorded/`) 갱신. 기반만 있는 코드를 두지 않는다.
- **입구마다 시험** — 건드린 규칙(state 결속·계정 유일·같은 계정·토큰 봉인·갱신 잠금·오류 가름)을 mailbox.md 「입구 표」의 입구마다 성공·거부로 시험한다(그 티켓에 없는 입구는 「해당 없음 — <티켓>」).
- 상태는 전이표로만 바꾼다(M0.2 ②). 테넌트 격리(`tools/check_tenancy.py`)·오류 갈래(M0.2 ①)를 따르고, 마이그레이션이 있는 티켓은 되돌림(`migrate kit_mailbox <이전>`) 시험이 있다.
- 시험은 외부 계정 없이 `FakeProviders`(공식 문서 응답 꼴, §6.5 꼴)로 돈다. 시험 하나 CPU 1.0초 안, 시각은 `FixedClock`, `sleep` 없음. 토큰·client secret 이 로그·오류·감사·Outbox payload 에 없음을 확인한다.

| 티켓 | 조각 · 완료 조건 | 앞 티켓 |
|---|---|---|
| G01 | **끝에서 끝 한 줄**: `kit_mailbox` 앱·`MailConnection`(microsoft·`connected` 만, 토큰 `EncryptedField`·`live_account_key`)·`MailConnectState`(state 서명·1회)·`MAILBOX` 설정·Slot `mailbox.provider`(`http`·`fake`)·`FakeProviders` + `outbound.use_network`·`POST /kit/mailbox/connect/`·콜백(교환 → `/me` 계정 식별 → 줄 저장)·`ensure_access`(잠금은 G03)·`send_mime`(Graph `sendMail` MIME). 완료: 데모에서 fake Microsoft 로 연결 → 연결 줄(토큰은 암호문, 주소는 `/me` 의 `mail`) → `sendMail` 한 통이 fake Graph 에 MIME 그대로 도착, state 틀림은 거부 | — |
| G02 | Google·실패 이유·계정 유일: Google 연결(ID 토큰 `sub`·`email`)·Gmail `messages.send`(raw)·실패 이유 여섯(`cancelled`·`state_mismatch`·`scope_missing`·`account_taken`·`provider_error`·`admin_consent_required` + 동의 주소)·`already_connected`·`live_account_key` 유일. 완료: 다른 테넌트에 연결된 계정은 `account_taken`(보안 기록)·해제된 줄은 안 막음·다른 세션·테넌트·사람의 state 거부·`AADSTS65001`·`90094` 에 동의 주소 | G01 |
| G03 | 갱신 잠금·오류 가름·다시 연결·끊기: `ensure_access` 줄 잠금 안 다시 읽기·새 갱신 토큰 같은 트랜잭션·오류 가름 표 줄마다·`mark_invalid`·신호 `mailbox.connection.invalidated`·`reconnect`(같은 계정만 `account_mismatch`, 토큰·만료·`scopes` 를 씀, 줄 tenant ≠ 요청 테넌트는 `NotFound`)·`disconnect`(Google 철회 + 토큰 지움)·`POST …/reconnect/`·`…/disconnect/`·감사·`kit_mailbox status`·`disconnect`. 완료: 동시 둘이 갱신 → 공급자 호출 한 번(PG·MySQL 장벽), `invalid_grant` 한 번에 `needs_reconnect`·신호 한 번·이후 호출은 나가지 않음, 429·5xx 는 상태 그대로, 다른 계정으로 다시 연결하면 거부, 다른 테넌트 줄의 다시 연결·끊기는 `NotFound`, 강제 갱신 뒤에도 401 이면 `needs_reconnect` | G02 |
| G04 | 받기 길(Microsoft): 범위 늘리기 `…/extend/`(`Mail.Read`, 같은 계정·범위 확인)·`list_folders`·`delta`·`ack_delta`·`delta(since=)` 첫 시작·시작점 만료 → 7일 메움·`truncated`·`get_message`·`mailbox_no_read`. 완료: 보내기만 연결 → 늘리기 → 폴더 목록·delta 가 머리만 돌려주고, 시작점 만료 뒤 8일 끊김은 7일치 + `truncated`, 다른 계정으로 늘리기는 거부, Gmail 줄의 읽기는 `mailbox_no_read` | G03 |
| G05 | 반송·보낸편지함·답장: `find_dsn`·`find_sent`(받는 이 + `In-Reply-To`/`conversationId` + 시각 창, 여럿이면 모두)·`send_mime` 의 Graph `reply`(MIME)·응답 잃음 → 효과 미상. 완료: DSN 0·1·여러 개, 보낸편지함 0·1·둘 이상 맞음, 보내기 시간 초과 뒤 `find_sent` 로 보낸 메일을 찾음 | G04 |
| G06 | 검토 환경·마무리·**판 올림**: `ENDPOINTS` 설정·`kit_mailbox.E001`–`E003`(운영에서 바꾸면 기동 거부)·`fake-server`(authorize 에서 계정 고르기·거부·범위 일부·다른 테넌트 연결됨·`AADSTS65001`)·`fake-put`·`fake-show`·`fake-revoke`·`fake-gap`·`fake-timeout`·`poll`·admin(읽기 전용 + `disconnect`, `secret` 칸 제외)·입구 표 시험·`MailboxClient` 밖 공급자 호출 AST 시험·`demo_seed`·7절 15번 E2E 한 바퀴·`spec/modules/mailbox.md` 최종·`django/CHANGELOG.md` 새 항목(「올릴 때」: `INSTALLED_APPS`·`MAILBOX` 설정·extras `mailbox`·`migrate`·공급자 앱에 콜백 주소와 `RETURN_URL`(관리자 동의) 둘 다 등록(안 하면 `AADSTS50011`)·클라이언트 키 이름 넷). **판 올림은 조율자 지시** | G05 |

### 6.4 Spring(Kotlin)

착수 조건(하나): Django 1차 묶음(K24)으로 실제 납품 1건이 나간 뒤. 각 티켓은 `spec/vectors/` 적합성 시험 통과 + `spring/example/`(같은 데모 백엔드, 같은 UI) 시나리오.

| 티켓 | 조각 | 앞 티켓 |
|---|---|---|
| S01 | Gradle 다중 모듈·Spring Boot 스타터 뼈대·M0.1 코어 확장(`SlotDefinition`·`KitSlots`·`KitAdapter`·`KitRegistry` — 개념 표대로)·M0.2 코어 도메인 도구(`KitException`·`StateMachine`·`OutboundTransport`·`OpsSettings`·`@KitSubscriber`·`PhoneNumber` — 같은 벡터)·벡터 실행기·예제 앱·로컬 Maven 저장소 납품 묶음(POM·Gradle 모듈 메타데이터·잠금 파일) | K24, Y01–Y18·X01–X04(규약·벡터) |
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

티켓 수: Django 33 + 코어 도메인 도구 18(Y01–Y18) + 코어 확장 4(X01–X04) + 커머스 8(C01–C08) + Spring 8 + 실연동 5 = **76**, 후속 1(X05 — 착수 조건 전에는 세지 않는다). 절 번호 6.3b(커머스 1판, D9)는 K33 뒤에 붙는 새 사슬이다. 절 번호 6.2a·6.2b는 명세가 생긴 차례(6.2a = D6, 6.2b = D7)이고, 문서에서 6.2b를 6.2a 앞에 둔 것은 **실행 차례**(Y01–Y18이 X01–X04보다 먼저 — X가 Y의 오류 체계·전송기·등록 표를 쓴다)를 따른 것이다.

옛 번호 → 새 번호(초안 1 → 2): K01–K12 그대로 / K13+K14 → K13(합침) / K15 → K14 / K25 → K15(1차로 당김) / K16 → K16 / K17 → K17 / K18 → K18 / K19 → K19 / K20 → K20 / K21 → K21 / K22 → K22 / K23 → K23 / K32(납품 묶음) → K24 / K24 → K25 / K26 → K26 / K27 → K27 / K28 → K28 / K29 → K29 / K30 → K30·K31(나눔) / K31 → K32. 초안 3에서 K33·L01–L05 추가(번호 변화 없음). D6에서 X01–X04 추가(K 번호 변화 없음 — 사슬 C·D가 이미 K 번호로 돌고 있어 끼워 넣지 않고 따로 붙인다).

## 7. 데모 앱·통합 시험

| 항목 | 내용 |
|---|---|
| 주제 | booking-settlement(학원): 수업·수강생·예약·결제·환불·월 정산·알림·AI 자동화, 교재·문구 상품·주문(M15) — 1·2차 모듈을 모두 지나는 유일한 주제 |
| 위치 | `django/example/`(백엔드) + `django/example/web/`(Next.js, `@sandcorp-kit/ui`) |
| 데이터 | 가상 학원 「한빛수학학원」 류 가상 이름, 번호 010-0000-xxxx, 2026-11 데이터. `manage.py demo_seed` |
| 외부 연동 | 기본 전부 fake(문서 예시 고정본·녹화 재생). CI·K 티켓 완료 판정은 외부 계정 없이 끝난다(D3). `DEMO_LIVE=1`(토스 테스트 키·솔라피 시험 발신·LLM 키)은 L01–L04가 끝난 뒤에만 쓴다 — 공개 데모(K33)에서는 켜지 않는다 |
| 공개 | `demo.example.com`(D5, K33): 가짜 데이터만·매일 04:00 KST 초기화·방문자별 임시 테넌트·쓰기 한도·가입/클라이언트 등록 끔 |
| 타입 | 환경 변수 `KIT_THEME=t1-classic…t5-mobile` |

**통합 시나리오** (pytest E2E 5 — 1–9번 한 시험, 11번 한 시험, 12번 한 시험, 13번 한 시험, 14번 한 시험 — + Playwright 1, CI에서 fake로)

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
11. 교재 판매 한 바퀴(M15, pytest E2E 하나 — `example/tests/`, fake 결제): 상품 목록(옵션 있는 교재·옵션 없는 문구) → 장바구니 담기(SKU 둘, 한 줄 수량 변경) → 주문 생성(라인에 상품명·옵션명·단가 스냅숏, 서버가 금액 계산) → fake 결제 완료 → 주문 `paid`·재고 차감·재고 기록 한 줄씩 → **같은 결제 완료 사건 한 번 더 → 재고 그대로** → 재고 1개짜리 SKU를 두 주문이 결제 → 뒤 주문 `refund_required` → 운영자가 M9 도구로 전액 환불(fake) → 완료 → `refunded`(환불 사건을 다시 전달해도 재고 그대로) → 취소된 주문에 늦은 결제 성공 → `refund_required`(운영자 알림) → 운영자 전액 환불 → `refunded`(재고 차감 없음). 판매 채널 fake에 상품·재고 동기화 기록이 남는다
12. 문의함 한 바퀴(M16, pytest E2E 하나 — `example/tests/`, fake 알림·메일): 익명 방문자가 문의 접수(honeypot 칸은 비움) → DB 열에는 이름·이메일·본문이 암호문 → 직원용 접수 알림 fake 채널에 1건(제목·본문에 이름·연락처·본문 조각 없음) → 같은 IP 가 한도(기본 15분 5회)를 넘기면 429 → honeypot 을 채운 접수는 응답은 같고 저장 0 → 접수 알림 어댑터를 실패시켜도 접수는 성공 → `inquiry.read`·`inquiry.read_contact` 가 있는 직원이 목록에서 마스킹 값(본문 포함)을 봄(접속기록 `view` 한 줄), 스코프 없는 직원은 403, 이름으로 검색하면 400 → 원문은 `privacy.reveal` + 사유로만(접속기록 `reveal`) → **예제 앱의 AI 답장 흐름이 새 모듈 위에 얹힌다**: 직원 A 가 본문 원문을 `privacy.reveal` + 사유로 열어(접속기록 `reveal`) `booking/inquiries.py` 의 초안 제안(AI 입력에는 본문만, 이름·연락처 없음) → 다른 직원 B 가 웹 세션에서 승인(A 본인은 거부) → 실행 때 얇은 어댑터가 모듈 `reply` 를 불러 fake 메일 1통·문의 `answered`(같은 승인 재실행도 1통, 어댑터가 호출자 키를 승인 id 로 둠) → `close` 로 닫기 → 운영 키 묶음에서 키 하나를 빼도 목록이 깨지지 않고 해당 필드는 표지, 그 행을 처리해도 암호문이 그대로 → 접수 1년 지난 문의 파기 작업 → 딸린 알림 메시지까지 파기, **예제의 `AiRun` 입력·출력과 `Proposal.payload`·`draft_text` 사본까지 파기(앱 어댑터가 더한 `subject_links`)**, 접속기록·감사에 개인정보 없음. 예제 앱의 회원 문의(`booking.Inquiry` — 수강생 FK·AI 초안·승인 답장, 위 5번)는 그대로 두고 건드리지 않는다.
13. 사용량·한도 한 바퀴(M17, pytest E2E 하나 — `example/tests/`, fake): 데모 AI 요약 한 번과 앱이 부른 kit 밖 호출 하나(`usage.record`, 단가표에 없는 모델) → `GET /kit/usage/summary` 가 용도·모델·날짜별 합과 `unpriced_requests` 1 을 낸다 → 채팅 경로 규칙(방문자 분당 3)의 네 번째 호출 → 429 + `Retry-After`, 다른 방문자·다른 테넌트는 통과 → 관리자가 `PUT /kit/usage/limits/<규칙>` 으로 한 테넌트 값을 올림 → 그 테넌트만 통과(다른 테넌트는 그대로 429)·감사 한 행, AI 주체의 값 쓰기는 거부 → 월 비용 한도 직전에서 AI 요약 → `budget_exceeded` `AiRun` + 429(제공자 호출 0) → 예약만 하고 정산하지 않은 호출을 만료 작업이 예약액으로 확정(`estimated_cost_usd`, `AiRun` `error`) → 가격 대조(fake 원천)가 차이를 찍되 표는 그대로, 다시 계산 dry-run 은 쓰기 0이고 `--apply` 는 비용만 바꿈 → 옛 원화 모양 시드를 이전한 뒤 같은 달 합이 USD 로 맞음(이 마지막 걸음만 마이그레이션을 되돌렸다 올려야 해서 같은 시나리오의 시험 파일 `test_usage_migration_demo.py` 가 맡는다 — 시험 한 개의 시간 한도 안에 같이 못 든다)
14. Slack 카드 한 바퀴(M18, pytest E2E 하나 — `example/tests/`, fake Slack): 관리자가 fake OAuth 로 연결(설치 줄의 토큰은 암호문) → 예약 카드를 채널에 게시 → 서명된 단추(확정) → 200 빈 본문·테넌트는 `team.id` 로만 → 워커가 처리기 한 번 → 예약 `confirmed`·카드가 현재 상태로 다시 그려짐 → 같은 요청 다시 → 처리기 그대로 한 번 → 게스트·다른 team·메일이 둘인 사용자는 ephemeral 거부 → 서명 틀림·6분 전 서명은 401 → `invalid_auth` 를 주입하면 `needs_reconnect`·이후 보내기 `dead`·채널 설정 그대로 → 다시 설치하면 연결됨
15. 메일함 연결 한 바퀴(M19, pytest E2E 하나 — `example/tests/`, `FakeProviders`): 관리자가 fake Microsoft 로 연결(토큰은 암호문) → 보내기 한 통이 fake Graph 에 도착 → 같은 계정 두 번째 테넌트 연결은 `account_taken` → 갱신이 동시에 둘이어도 공급자 한 번 → `invalid_grant` 를 주입하면 `needs_reconnect`·신호·이후 호출 거부 → 다른 계정으로 다시 연결은 거부·같은 계정은 복귀 → 범위 늘리기 뒤 delta 가 머리를 돌려줌 → 끊기

## 8. 버전·배포

| 항목 | 내용 |
|---|---|
| 판 번호 | SemVer, 언어별 태그: `django-vX.Y.Z`, `spring-vX.Y.Z`, `ui-vX.Y.Z`. 규약은 `spec-vN`(호환 깨질 때만 올림). 각 구현은 따르는 규약 판을 선언. 첫 납품 전까지 0.x. |
| 개발 중 설치 | Python: uv git 의존성(태그 고정, ssh — 원본 키트과 같은 방식). Maven·npm: GitHub Packages(조직 비공개). |
| 납품 | **고객 저장소에 산출물을 넣는다.** `tools/kit-vendor`가 고객 저장소 `vendor/`에 넣는 것: Python 휠 + sdist(빌드 가능한 전체 소스), npm tgz(소스 포함), Spring은 **로컬 Maven 저장소 배치**(`vendor/maven/kr/co/sandcorp/kit/<모듈>/<판>/`에 jar·sources jar·POM·Gradle 모듈 메타데이터 `.module`·체크섬 — `flatDir`은 POM을 읽지 못해 전이 의존성을 잃으므로 쓰지 않는다), 그리고 빌드 가능한 키트 전체 소스 묶음(`vendor/src/sandcorp-kit-<판>.tar.gz`). 고객 저장소는 `pyproject`(`[tool.uv.sources]` path) + `uv.lock`, Gradle `maven { url = uri("vendor/maven") }` + 의존성 잠금(`gradle.lockfile`)·의존성 검증(`verification-metadata.xml` SHA-256), npm `file:` + `package-lock.json`으로 가리킨다. `vendor/SHA256SUMS`에 모든 파일 해시. 키트의 제3자 의존성(PyPI·Maven Central·npm 공개 패키지)은 공개 레지스트리에서 잠금 파일 해시로 받는다 — 고객 빌드는 샌드코프 저장소·레지스트리 없이 된다. 이것을 K24 완료 판정에서 시험한다: 깨끗한 컨테이너, 공개 레지스트리만 허용(샌드코프 GitHub·GitHub Packages·ssh 차단). 폐쇄망 고객에게는 `kit-vendor --with-deps`로 제3자 의존성까지 `vendor/wheelhouse/`·`vendor/npm-cache/`·`vendor/maven/`에 넣고(`uv sync --offline --find-links`, `npm ci --offline`, Gradle `--offline`), 네트워크 완전 차단에서 빌드·시험이 되는지 같은 티켓에서 확인한다. |
| 유지보수 | 납품마다 키트 판을 고정. 하자담보 기간에는 그 minor에 수정 판(patch)을 내 `vendor/`를 바꾸는 PR로 준다. |
| 변경 기록 | `CHANGELOG.md`(언어별), 마이그레이션 주의는 「올릴 때」 절. |
| 품질 문턱 | 태그 전 CI: 단위·벡터·데모 E2E·mypy strict·ruff·라이선스 검사(의존성 중 GPL/AGPL 없음). |

## 9. 라이선스·납품 계약 문구 초안

> ① (기존 범용 자산) 결과물 중 수급인이 계약 전부터 보유하거나 여러 고객에게 재사용하려고 독립적으로 개발한 범용 소프트웨어 구성요소로서, 납품 시 결과물의 `vendor/` 폴더에 수급인이 배포한 판 그대로 들어 있는 것(이하 「샌드코프 키트」라 하며, `sandcorp_kit`·`@sandcorp-kit`·`kr.co.sandcorp.kit` 패키지명, 판 번호와 `vendor/SHA256SUMS`로 식별한다)의 저작권과 그 밖의 권리는 수급인에게 남는다. 도급인 또는 그가 맡긴 제3자가 이를 고친 경우에도 그 안의 원래 부분은 샌드코프 키트로 본다. 수급인은 샌드코프 키트를 다른 고객에게 제공하고 개량할 수 있으며 이 계약은 이를 제한하지 않는다.
>
> ② (도급인 전용 결과물) 이 계약에 따라 도급인을 위하여 작성한 부분, 즉 도급인 전용 화면·업무 로직·데이터와 샌드코프 키트를 도급인용으로 확장하거나 고친 부분(`vendor/` 밖의 확장 코드와 `vendor/` 안 파일을 고친 차이분)의 권리는 대금을 모두 지급한 때 도급인에게 귀속된다. 다만 수급인은 그 차이분 중 도급인의 업무 고유 내용이나 영업비밀이 아닌 일반 결함 수정과 도급인 업무에 고유하지 않은 범용 개선을 샌드코프 키트에 반영하여 비독점적으로 쓸 수 있다.
>
> ③ (사용권·소스 제공) 수급인은 도급인에게 샌드코프 키트를 추가 대가 없이 비독점적으로 사용·복제·수정할 수 있는 권리를 부여하고, 납품 시 빌드 가능한 샌드코프 키트 전체 소스를 결과물과 함께 제공한다. 도급인은 결과물과, 도급인이 자기 내부 업무에만 쓰는 소프트웨어(계열사를 포함한 제3자에게 제공·판매하는 것은 제외)에 샌드코프 키트를 쓸 수 있다. 이 사용권은 대금을 모두 지급한 때부터 영구적이고 철회할 수 없다. 그 전에는 검수·시험과 이 계약의 이행에 필요한 범위에서 쓸 수 있고, 계약이 도급인의 책임으로 해제되면 소멸한다. 도급인은 개발·운영·유지보수를 맡긴 제3자(수급인이 아닌 유지보수 업체를 포함한다)에게 샌드코프 키트를 사용·복제·수정하게 할 수 있다. 도급인은 그 제3자가 도급인을 위한 일 밖에서 샌드코프 키트를 쓰거나 반출하지 않도록 하여야 한다. 도급인이 결과물에 관한 권리를 양도하거나 합병·분할·영업양도로 이전하면 이 사용권은 양수인 등에게 함께 이전되고, 양도인은 이전 뒤 이를 행사하지 않는다.
>
> ④ (제한) 도급인은 샌드코프 키트를 결과물과 분리하여, 또는 결과물이 아닌 소프트웨어의 구성요소로 제3자에게 판매·대여·배포하거나, 누구나 받을 수 있는 곳에 소스를 공개할 수 없다. 결과물(도급인이 고치거나 확장한 것 포함)을 그 사업과 함께 넘기는 것은 이에 해당하지 않는다. 이 밖의 제한은 ③에 적은 것 말고는 두지 않는다.
>
> ⑤ (독립 동작·하자담보) 결과물은 수급인의 서버나 서비스에 의존하지 않고 도급인의 서버에서 동작하며, 수급인은 하자담보 기간 동안 샌드코프 키트의 결함 수정본을 제공한다. 하자담보 기간이 끝난 뒤 수급인은 새 판·기능 갱신·지원을 제공할 의무가 없으며, 이는 별도 유지보수 계약으로 정한다. 도급인 등이 고친 부분, 수급인이 통제하지 않는 외부 서비스의 변경으로 생긴 결함은 하자담보 대상이 아니다. 수급인의 손해배상 책임은 고의 또는 중대한 과실이 없는 한 이 계약의 대금을 한도로 한다.

문구는 변호사 검토 전 초안이다. 견적서·계약서 본문의 「결과물의 권리는 도급인에게 귀속」 같은 일반 조항은 이 조항을 예외로 명시해야 충돌하지 않는다(「제○조에도 불구하고 샌드코프 키트는 제○조에 따른다」).

## 10. 결정

D1–D5 결정됨(대표, 2026-12-01, 항목 77). D6 결정됨(대표, 2026-12-01). D9 판 나누기·원장 정본·1판 범위는 대표 결정(2026-12-04), 차감 시점 등 세부는 조율자 추정(M15 절에 표시). D10 M16 문의함은 답장 방식이 대표 결정이고 나머지는 대장·작업자 추정(M16 절에 표시). D11 비용 USD 저장·`AiBudget` 합침은 대표 결정, 나머지는 대장 추정과 작업자 추정(M17 절에 표시). D12 M18 Slack 의 HTTP 꼴은 대표 결정, 요구는 대장 지시서, 세부는 작업자 추정(M18 절에 표시).

| # | 결정 | 결과 | 반영 위치 |
|---|---|---|---|
| D1 | 고객에게 주는 키트 권리의 폭 | 수정·양도 승계·소스 제공을 허용한다. 금지는 결과물과 분리한 재판매·재배포 하나. 고객 전용 변경분은 고객 소유, 고객이 맡긴 다른 유지보수 업체도 사용 가능. 크몽·위시켓 견적서에 「재사용 구성요소 포함, 사용권 제공」 한 줄을 늘 넣는다. | 9절 ③·④, 8절 납품 |
| D2 | 전자서명 수준 | 키트 간이 서명(연락처 통제 확인 코드 + 서명 방식 동의 + 해시 증적 — 실명 신원 확인 아님). 인증서 기반 서명·외부 전자계약 서비스 연동은 범위 밖 — 고객이 요구하면 별도 견적. | M10, K29 |
| D3 | 개발·시험용 외부 계정(토스페이먼츠·포트원, 솔라피, 카카오·네이버·구글 개발자 앱, LLM 키) | 나중에 만든다. 그때까지 모든 시험은 fake 어댑터나 문서 예시 고정본·녹화 재생으로 돌고, 어떤 K·S 티켓도 완료 판정에 실계정이 필요하지 않다. 실연동 시험은 계정이 생긴 뒤 L01–L05로 분리. 계정을 열 때 회사 명의, LLM은 월 한도를 건다. 실제 납품에서는 전부 고객 명의로 다시 연다. | 0절 원칙, M2·M6·M9 시험, K08·K14·K18·K26·K27, 6.5 |
| D4 | 알림 대행사 첫 연동 | 솔라피. NHN Cloud 등은 고객 요구 시. | M6, K14, L02 |
| D5 | 데모 공개 | booking-settlement 데모를 `demo.example.com`(demo 하위 도메인)에 fake 연동 상태로 공개하고 크몽 포트폴리오 링크로 쓴다. 공개 조건(가짜 데이터·매일 초기화·악용 방지)은 K33 완료 조건. | 7절, K33, L05 |
| D6 | DDD용 공통 확장 | 코어에 확장 패키지(Slot·Slots·Adapter·Registry)를 한 벌 두고 기존 어댑터·등록부를 그리로 옮긴다. 별도 스펙(사슬 C 뒤·사슬 D 앞)이고, 사슬 D의 새 어댑터는 처음부터 이 꼴로 만든다. Spring도 이름과 뜻이 같은 개념을 둔다. 세부 규약은 M0.1. | M0.1, 6.2a |
| D7 | 코어 도메인 도구(2026-12-01) | 코어에 여섯 가지를 한 벌 둔다 — 도메인 오류 체계(갈래 여섯과 HTTP·MCP·워커 변환 한 곳, 공개 경계별 계약), 상태 전이표(`ImportJob`·`JobRun`·`AiRun`·`Outbox` 넷 — 조건부 UPDATE, 임대 의미는 그대로), 안전한 외부 HTTP(SSRF 관문), 운영 설정 등록부, 이벤트 구독 멱등, `PhoneNumber` 값 객체. 기존 오류·상태 기계·외부 호출·전화번호 처리를 옮긴다. 넣지 않는 것: Repository 계층, 복식부기 원장, rate limit, 선언형 조건, plan-execute-undo. 사슬 C 뒤·Slot 사슬(D6) 앞. | M0.2, 6.2b Y01–Y18, M0·M0.1·M2·M5·M6·M7·M9·M10·M12·M13, K26·K30·K33 |
| D8 | 키트 사용권의 폭 보강(D1 보강, 대표 2026-12-01) | 도급인은 결과물과, 도급인이 자기 내부 업무에만 쓰는 소프트웨어(계열사를 포함한 제3자에게 제공·판매하는 것은 제외)에 키트를 쓸 수 있다. 결과물이 아닌 소프트웨어의 구성요소로 넘기는 것은 금지. 계열사는 별도 계약. 키트 소스를 누구나 받을 수 있는 곳(공개 저장소·공개 배포물)에 올리는 것도 재배포로 금지한다. | 9절 ③·④ |
| D9 | M15 커머스 판 나누기·원장 정본·차감 시점(대표 2026-12-04 + 조율자 추정) | **대표 결정**: 1판은 상품·옵션(조합 = SKU)·재고·장바구니·주문이고 M9와는 `resolve_order`·Slot `payments.gateway`로 잇는다. 상품·재고·주문의 정본(원장)은 키트가 갖고, 외부 판매 채널은 Slot/Adapter(M0.1)로 동기화한다. 첫 적용 앱은 키트 데모(`django/example`)만. 2판 = 쿠폰·배송비, 3판 = 정기구독. **조율자 추정**: 재고 차감은 결제 확정(`payments.payment.paid`) 때 한 번 — 장바구니·주문 생성은 예약하지 않고 주문 생성은 재고 확인만. 확정 때 모자라면 `refund_required`로 보내 M9 환불로 잇는다(초과 판매 처리 한 곳). 리뷰 1판 조율자 결정: 취소 뒤 늦은 결제는 초과 판매처럼 `refund_required`(추가 결제는 주문 그대로)로 두고 운영자 알림, 환불 때 재고 자동 복원 없음(운영자 조정), `paid` 뒤 되돌림은 환불뿐이고 환불 완료와 주문 전이는 한 묶음, 주문당 결제는 하나로 결속. **조율자 결정 — 2판 리뷰로 범위 줄임**: 키트가 스스로 시작하는 환불(시스템 환불)과 `refunding` 상태는 1판에서 뺀다 — 환불은 운영자가 M9 도구로 하고, 자동 환불은 2판 후보로만 둔다. 금액은 최소 단위 정수·KRW 하나. Django만(Spring은 다음). | M15, 6.3b C01–C08, 7절 11번 |
| D10 | M16 문의함 범위·봉인·스팸 제한(대표 결정 + 대장 추정 + 작업자 추정) | **대표 결정**: 답장은 처리 표시 + 메일 답장(선택, M6 notify) — AI 초안·승인 답장은 모듈에 넣지 않고 예제 앱에 남긴다. **대장 결정(2026-12-05)**: 본문도 봉인한다(`EncryptedField`, 이름·연락처와 같은 `on_failure` 규칙, 본문 검색 없음) — 까닭: 문의는 하루 몇 건이라 본문 검색이 필요 없고, 본문에 연락처·민감 정보가 흔해 평문 1년 보관 위험을 받지 않는다. **대장 추정**: 한 모델에 익명·회원 둘 다(`submitter_sub` 선택)·이름·연락처는 처음부터 `EncryptedField`·`TenantScoped`(단일 사이트는 기본 테넌트) / 상태 `open`·`answered`·`closed` + 시각 필드, 전이는 M0.2 ② 전이표와 순수 함수 / 스팸은 honeypot + IP 제한(DB 시도 표·IP 해시 키·창·횟수 설정), IP 해석은 audit `TRUSTED_PROXIES` 규칙, 예제 `public/limits.py` 를 본체로 올림 / 접수 때 사건 발행(채널은 앱이 고름)·알림 제목·본문에 개인정보 금지·알림이 실패해도 접수 성공 / 보관 1년 + 모든 조회 입구에 `AccessLog`를 모듈이 등록 / 관리 화면은 목록·필터·처리 완료만 / 다른 사이트로 넘기는 전달 대기열·서버 간 공유 비밀 입구는 모듈 밖(앱 어댑터), 모듈은 접수 사건·`reveal` 경계만. **판단 — 복호 실패를 견디는 봉인 필드는 M13 `EncryptedField` 의 옵션으로 올린다**(문의함 전용 필드로 두지 않는다 — 근거 M16 절). **작업자 추정**: 연락처를 `email`·`phone` 으로 나눔·메일 답장만(SMS 없음)·`import_record` 한 함수로 앱 이전 길·일반 rate limit 도구를 만들지 않고 시도 표를 문의 전용으로 둠(M0.2 「넣지 않는 것」 유지). Django만(Spring은 다음). | M16, 6.3c Q01–Q08, 7절 12번, M13 「복호 실패 표지」 |
| D11 | M17 사용량·한도(대표 결정 + 대장 추정 + 작업자 추정) | **대표 결정**: 비용은 USD 로 저장하고 원화는 표시 때만 환산한다. kit ai 의 `AiBudget` 은 M17 로 합친다(ai 가 `reserve`/`settle` 을 부른다) — 기존 ai 데이터는 이전 마이그레이션으로 KRW → USD 로 옮긴다. **대장 추정**(M17 절 표에 표시): 테넌트 1급·주체·용도·모델 차원과 일(KST) 버킷의 원자 더하기(PG·MySQL·SQLite)·규칙 = (범위, 측정값, 창) + hard·soft, 값은 테넌트별·기본 DB 저장 + 고빈도 요청 제한용 캐시 자리·429 + `Retry-After`·비용 한도는 ai 의 예약 → 정산 일반화(넘침 없음)·단가표 하나(모르는 모델은 `None`)·LiteLLM 대조 명령(표를 고치지 않음)·다시 계산 명령(기본 dry-run)·`record` 공개 진입점·Langfuse·Prometheus 선택 어댑터. **작업자 추정**: 앱 이름 `kit_usage`, 분 창은 요청 수만·고정 창만, 카운터가 한도의 정본이고 일 버킷은 보고용, 캐시 길은 DB 로 되돌아가지 않음(hard 는 닫힘 503·soft 는 통과), 비용 hard 한도는 `reserve`→`settle` 로만 보장(`record` 는 관찰), 예약 만료 15분, 이전은 멈춘 배포에서만·비율은 명시한 설정에서만(코드 기본값 없음)이고 정한 비율은 이전 상태 표 `UsageMigration` 에 저장해 재개·되돌림이 그것만 씀, ai 월 기본 한도 USD 36, 로그인 제한과 합치지 않음, Spring 은 다음. D7 의 「코어에 rate limit 을 두지 않는다」는 그대로(M17 은 코어 밖 모듈). | M17, M5 「M17 합침」, 6.3c U01–U08, 7절 13번 |
| D12 | M18 Slack 연결·카드(요구 = 대장 지시서, HTTP 꼴 = 대표 결정, 세부 = 작업자 추정) | **대표 결정(2026-12-06)**: HTTP 는 django-ninja 라우터로 내보내고 쓰는 앱이 메인 `NinjaAPI` 에 붙인다. **요구(대장 지시서)**: OAuth v2 설치·v0 서명 + 5분 창·테넌트는 서명된 본문 `team.id` 로만·3초 ack 뒤 Outbox·재전송 한 번만·사람 잇기 세 조건·카드 줄·늘 현재 상태로 다시 그림·토큰 무효 시 멈춤·채널 읽기·접두사별 처리기 등록. **작업자 추정**(M18 절·slack.md 에 표시): 설치 줄 전이표와 `live_team_id`·`live_tenant_id`(테넌트당 살아 있는 설치 하나)·`already_connected`·`users.info` 로 게스트·메일 판정·`chat.postEphemeral`·재전송 키 `team_id:trigger_id`·다시 그리기 순번·사건 입구 하나·스코프 둘. 넣지 않는 것: Repository 계층, slash command·대화 봇·모달·Enterprise Grid·사용자 토큰. | M18, 6.3d H01–H06, 7절 14번 |
| D13 | M19 메일함 연결(요구 = 대장 지시서, 세부 = 작업자 추정) | **요구(대장 지시서)**: 연결 줄·Google·Microsoft 범위와 state 결속·실패 이유 여섯·같은 계정만 다시 연결·갱신은 줄 잠금 안 다시 읽기·오류 가름 표·공급자 API 얇은 감쌈·검토 환경 설정·명령 한 표. **작업자 추정**(M19 절·mailbox.md 에 표시): 신호 `mailbox.connection.invalidated`·`already_connected`·`account_mismatch`·delta 시작점 `cursors`·`ack_delta`·`get_message`·`delta(since=)`·`mailbox_not_allowed`·강제 갱신 뒤 401 → `needs_reconnect`(`unauthorized`)·스코프 둘. **확정 요구와 다름**: Microsoft 끊기는 철회 호출 없이 토큰만 지운다. 넣지 않는 것: Repository 계층, 푸시·Gmail 받기·개인 Microsoft 계정·공유 사서함·앱 전용 권한·메일함 쓰기. | M19, 6.3e G01–G06, 7절 15번 |

D6 세부 결정(2026-12-01) — 대장: ① 대체 발송 사슬은 keyed Slot의 `fallback` 선언으로 두고, `Slots`는 「앱 하나의 자리 묶음」 한 뜻만 가진다. 최종 실패·문구·1회 정책은 M6. ② 운영 fake는 실행 중에도 막는다. 판정은 `DEBUG`가 아니라 명시 설정(`DEMO_MODE`·`ALLOW_FAKE`·`TESTING`)이고, 배포 점검(`check --deploy`·`kit_check`)도 그대로 둔다. ③ 테넌트별 DB 비밀은 미룬다 — `SlotBinding`은 계정 이름만, 셀프 온보딩은 K31 뒤 후속 X05. 조율자: ④ 차례는 사슬 C → 「코어 도메인 도구」 사슬 → Slot 사슬 → 사슬 D, Slot 오류는 도메인 도구 오류 체계 위. ⑤ 어댑터 직접 생성 AST 검사는 `tools/check_adapters.py` 별도 파일·같은 CI 단계, 실행 중 검증은 공통 해석 경계. ⑥ 티켓 번호는 X 접두어.

## 11. 리뷰 반영 기록

### 리뷰 반영 기록 (1판)

적대적 리뷰 1판 결과(판정 「고쳐서 다시」, 막힘 15·고칠 것 30·취향 2). 사실 지적은 공식 문서·사내 인증 서버·사내 업무 앱 코드로 확인했다. 확인처는 각 줄 끝 괄호.

**막힘**

| # | 지적 | 처리 |
|---|---|---|
| B1 | 납품물 고객 소유 ↔ 키트 권리 유보·제3자 허락 금지 충돌 | 반영 — 9절을 ①기존 자산 ②고객 전용 변경분(고객 소유) ③사용권(고객이 맡긴 다른 유지보수 업체 포함) ④제한 ⑤독립 동작으로 나눔, 일반 귀속 조항과의 예외 문구 안내. D1 갱신 |
| B2 | 테넌트를 먼저 잡힌 것으로 고름 | 반영 — M0 후보 전부 모아 불일치 400, 토큰 기준, 세션은 활성 멤버십 확인 |
| B3 | 외부 issuer에 `sub`만 | 반영 — M2 `FederatedSubject(iss, sub)`·`TRUSTED_ISSUERS`·`FederatedClient`, M1 클라이언트 주체 실효 스코프 |
| B4 | 매니저·Hibernate 필터로 격리 불충분 | 반영 — M0 base 매니저·`get_scoped`·벌크·raw·워커 문맥·교차 FK 규칙과 우회 시험, Spring `find()` 보완(Django는 정방향 FK에 `_base_manager`를 씀 — 공식 문서) |
| B5 | 자기 역할 스코프 수정으로 승격, owner 동시 강등 | 반영 — M1 위임 상한·자기 역할 편집 금지·전역 역할 수정 금지·owner 행 잠금 |
| B6 | 모델 쓰기 도구가 서비스 함수를 안 거침 | 반영 — M3 쓰기 경로 규칙, `ModelToolset` `write_fields`·`service` 필수 |
| B7 | confirm 토큰은 연속 실행을 못 막음 | 반영 — 사내 업무 앱 `confirm.py` 주석도 같은 한계를 적음. M3 재확인과 「사람 승인 필요 도구」(Proposal·웹 세션 승인) 분리, 2.3 관찰 문장 수정 |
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
| F3 | OIDC인데 EdDSA만, ID 토큰 계약 없음 | 반영 — ID 토큰 RS256 필수(OIDC Core 15.1)·필수 클레임·nonce·`openid` 조건·`typ` 구분. 사내 인증 서버는 ID 토큰도 EdDSA라 그대로 이식하지 않음 |
| F4 | `resource`↔`aud` 결속 시험 없음 | 반영 — M2 「resource 결속」·벡터, M3 `aud` 검사(MCP 인가 규격 2025-11-25: 양쪽 요청에 `resource` MUST) |
| F5 | Streamable HTTP 불완전 | 반영 — M3 전송: 202·GET/DELETE 405·Origin 403·판 헤더(없으면 2025-03-26, 틀리면 400)·initialize 협상(전송·생명주기 규격 확인, 사내 업무 앱 `views.py`가 이미 같은 동작) |
| F6 | 유출 키·동의 철회·멤버십 정지 시 토큰 | 반영 — M2 「회수」: `RevokedGrant`·`kit_keys revoke`·JWKS 캐시 무효화·최대 유예 10분, 동시 리프레시 시험 |
| F7 | 토큰·OTP·개인키·암호화 키 저장 기준 | 반영 — M2 「비밀 저장」(사내 인증 서버 `code_hash`·`token_hash`·`private_key_encrypted` 방식), M13 재암호화·폐기·인덱스 재계산 |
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

리뷰 결과(막힘 4, 고칠 것 6, 취향 3). 전부 반영, 반박 0.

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

리뷰 결과(막힘 0, 고칠 것 4, 취향 3). 전부 반영, 반박 0.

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

리뷰 결과(판정 「통과」, 막힘 0, 고칠 것 2, 취향 2). 전부 반영, 반박 0. 이 판으로 명세 확정.

| # | 지적 | 처리 |
|---|---|---|
| F1 | 웹훅 누락 복구가 jobs에 기대는데 notify는 jobs 비의존, K15가 K14 뒤 | 반영 — jobs를 당기지 않고 M6 ⑤를 코어 Outbox 지연 상태 조회(10분~24시간 간격 늘림, 미확정이면 `unknown`·운영 알림)로 바꿈. 5절 「notify: core」 의존과 K14(K13 뒤) 순서가 그대로 맞음. jobs 미설치 상태 복구 시험 추가(K14) |
| F2 | 토스 `PAYMENT_STATUS_CHANGED`에 `eventId` 없음, 전송 id는 매번 바뀜 | 반영(토스 웹훅 이벤트 문서로 확인 — 「`PAYMENT_STATUS_CHANGED`처럼 본문에 `eventId`가 없는 웹훅도 있습니다」, `tosspayments-webhook-transmission-id`는 「보낼 때마다 새로 발급되므로 중복 처리에 쓰지 마세요」, `eventId`는 재전송에도 같은 값) — M9: 안정 id가 있으면 id로 중복 제거, 없으면 매번 재조회하되 변화 없으면 판·이벤트 그대로(멱등 반영), 상태 이벤트는 (payment, 상태, version) 유일. `last_event_at`으로 재조회를 생략하던 문구 삭제. 전송 id만 바꾼 3회 수신 시험(K26) |
| T1 | `ImportJob.status`에 `committing` 없음 | 반영 — M7 열거형에 `committing`(임대 만료 시 `validated`로 되돌림) 추가, K17에 열거형·전이표 일치 명시 |
| T2 | 공개 데모는 공용 계정만인데 시나리오 1이 소셜 첫 로그인 | 반영 — 7절 시나리오 1에 공개 모드 치환(공용 관리자 체험 계정 로그인) 명시, K33 ④에 치환과 「소셜 로그인 버튼 없음·가입 거부」 확인 추가 |

**티켓 변화**: 수 46 그대로. 내용이 바뀐 티켓 4개: K14·K17·K26·K33. 앞 티켓 변화 없음.

### 리뷰 반영 기록 (5판 — M0.1 코어 확장 적대 리뷰)

리뷰: Codex 적대 리뷰(PR #72, tip 763eb4a — 막힘 6, 고칠 것 12, 사소 2). 전부 반영. 막힘 4·5·6은 같은 꼴(규칙이 한 입구에만 걸림)이라 M0.1 「공통 해석 경계」 하나와 입구 표로 묶었다.

| # | 지적 | 처리 |
|---|---|---|
| B1 | 전역 계정의 존재만 보고 테넌트 사용 권한이 없음 | 계정 `TENANTS`(허용 목록·명시 공용 `"*"`), 경계 ② — bind·DB 검사·해석·기록 해석 모두, 다중 테넌트 무문맥 → `TenantRequired` |
| B2 | 첫 호출 전 계정 고정 계약 없음 | 「고정 시점」 — 알림은 Outbox 임대 중 `sending` 저장과 같은 저장으로, 결제는 `prepare`에서. 재시도·lookup·status·능력 판정은 고정값 |
| B3 | 별칭 재사용·기존 행 이관 없음 | 별칭과 불변 계정 `ID` 분리, 기록은 `ID`, 「계정 옮기기」 유지 기한(미확정 기록 0까지), 「기존 행」 확실하면 이관·아니면 수동 `assign` |
| B4 | 운영 fake 거부가 기동 전 검사뿐 | 경계 ⑤ — 모든 해석 때, `DEBUG` 대신 `ALLOW_FAKE`·`TESTING`·`DEMO_MODE`, 입구별 시험 |
| B5 | 필수·인터페이스·능력 검증의 공통 경계 없음 | 「공통 해석 경계」 ①–⑥ + 입구 표(HTTP·워커·관리 명령·bind·기록 조회·health·점검·시험 override·watchdog 직접 알림), override는 `TESTING`만, import·생성 전후 순서, 어댑터 모듈 최상위 부작용 금지 |
| B6 | 공개 Registry 직접 등록이 모듈 검증을 건너뜀 | `Registry.validate`가 register·replace·override 모두에, 모듈 필수 검증을 그리로. 전역 Registry·Slot 이름 교체 금지 |
| F1 | 계정 선택 형식·별칭 정체성 없음 | 바인딩 값 공통 형식(이름 또는 `{adapter, account}`), 옵션 이름공간 (자리, 어댑터, 별칭), `UnknownAccount`, 설정의 점 경로 금지 |
| F2 | required 범위·기존 기본값 불명확 | keyed `default` 맵·`"same_name"`, 키 단위 병합, 빈 문자열은 구조 오류, `UnknownKey`는 `KeyError` 상속, required는 시험에서도 fake로 안 떨어짐 |
| F3 | 계정 결속이 M6·M9에 덜 반영 | 조회·유일 (tenant, adapter, account_id, provider_id), M6 `Message`·③, M9 `Payment.adapter·account_id`와 `store_id` 구별 |
| F4 | Registry 「같음」·재등록이 기존과 다름 | `identity`(모듈·qualname — 객체 동일성 아님), 같으면 갱신, 모듈별 조회 동작 표(정렬·`None`·`UnknownAction`·미등록 연산자 거짓·미등록 topic `LookupError`) |
| F5 | isolated가 빈 등록부 고정구를 대체 못 함 | `override(clear=True)`, 「초기 탐색 완료」 뒤 봉인(지연 등록 금지), 중첩 LIFO, 스레드 규칙 |
| F6 | 발신번호 검증·설정 이전 어긋남 | `required_options`, E001 계정마다(fake 제외), `message_body`에 sender 전달, M6 문구 갱신 |
| F7 | 연결 응답 「구성됨」 모호 | `slot.describe` — 문맥 테넌트 유효 바인딩·출처, 생성·health 없음, 표시 범위·키·정렬 유지 |
| F8 | health 무과금·속도·3초 보장 불충분 | 문서 근거 엔드포인트 표(없으면 unknown), 절대 기한 3초(DNS 포함), 계정 중복 제거·15분·동시 4·예산 20초·429 미룸, 비밀 없는 detail |
| F9 | health down이 기동 실패 | 기동·`kit_check` 기본은 health를 부르지 않음, `--health` 선택, watchdog 연속 두 번 `down` 알림 |
| F10 | 지연 import와 시작 오류 시점 모호 | 「적재 시점」 표 — 탐색은 선언만, check는 선택 클래스만 import, WSGI 기동 검사, 검사 없이 뜬 프로세스는 첫 해석에서 같은 오류. 최소 설치 CI 잡 |
| F11 | 「모든 외부 효과는 Slot」과 예외 충돌 | 불변식 ① 대상 외부 효과 정의, 예외 표에 M2 소셜·CIMD·Django 메일 백엔드, watchdog 직접 알림은 경계 통과, AST 범위(별칭·partial·import_string)와 예외 경로 |
| F12 | 티켓 완료 조건·의존 실행 불가 | X01–X04 실패 경로·입구마다 시험·spec·벡터 배정, 의존(도메인 도구 오류 체계·K12·K15·K17·K20·K14), S01에 X01–X04, X03 문구를 「MCP 시험 도우미만 제거, sheets 조회 유지」로 |
| N1 | 실제 데모 도메인 | `demo.example.com`으로 |
| N2 | D6에 세부 초안 섞임 | D6는 승인 범위만, 세부 결정은 표 아래 한 단락, 규약은 M0.1 |

**티켓 변화**: X01–X04 내용·의존 바뀜, 후속 X05 추가(세지 않음). S01 앞 티켓 +X01–X04. K33 도메인 표기만.

### 리뷰 반영 기록 (6판 — M0.2 코어 도메인 도구 적대 리뷰)

조율자 결정 넷: ① `NeedsHuman` 기존 두 오류는 500 그대로, 202는 확인 대기 리소스 + 조회 계약이 있는 비동기 API만 ② `AiBudgetExceeded` 429는 `Rejected`, 다음 결산 주기 재실행은 규칙 스케줄의 명시 정책 ③ 15xx·050x는 파서가 보존, 수신 가능 여부는 채널 정책 ④ code 공유는 `invalid_token` 400/401만, 호환 벡터로 검사.

| # | 지적 | 반영 |
|---|---|---|
| B1 | `invalid_token` 400/401을 한 갈래로 강제 | M0.2 ① 「공개 경계 계약」 — (경계, code, 상태) 단위, 공유 예외는 `invalid_token` 두 행 + 벡터 |
| B2 | `NeedsHuman` 매핑이 lookup·failed·후처리를 안 정함 | ① 「워커 결과」 단계별 표(`send`·`lookup`·콜백·`Message`·대체 발송·알림) |
| B3 | `owned`가 마감 미확인, requeue가 토큰 초기화 | ② `lease_gen`(단조)과 `attempts` 분리, `owned`에 `locked_until > now`, 만료 경계·ABA 시험 |
| B4 | claim 반환에 복구 정보 없음, 간선별 식 차이 | ② `Claim.reclaimed`·직전 상태(원자적), `Edge.lease(row)`·`stale`·`where`·`order_by`로 지금 식 보존, 전환 중 행·`--drain` |
| B5 | 업무 효과의 커밋 경계 없음 | ② `owned_effect`(0행이면 블록 롤백), 「업무 효과 결속」 ImportJob·Proposal(CAS·고정 키)·Message(Outbox 주인 결속) |
| B6 | 효과 확실성을 오류 갈래로 판단 | ③ `OutboundFailed(stage, effect)`, 응답 읽기 실패는 모두 `effect=possible`, `OutboundRefused`는 바이트 쓰기 전만, 부른 쪽 규칙 |
| B7 | operator 권한이 문자열, 출처·자격증명 위임 없음 | ③ 전송기 객체(`public`·`configured(origins, credentials)`), 다음 홉은 같은 출처만 자격증명 |
| B8 | 운영 설정의 테넌트 결속·키 범위 행렬 없음 | ④ 「쓰기 행렬」을 함수 안에서, 다른 테넌트 → `NotFound`, `global_only`, 전역은 `system`만 |
| B9 | 첫 쓰기 경합·이력·감사·캐시 커밋 경계 | ④ `scope_key` 유일(지원 DB 전부)·savepoint 재시도·한 atomic·감사 실패 롤백·더러움 표시(`on_commit`) |
| B10 | 30일 보관이 늦은 사건·재큐를 못 덮음 | ⑤ 멱등 키 다섯(테넌트·출처·이름·그룹·id), 영속 tombstone + `REPLAY_DAYS` 밖 거부 |
| B11 | OptOut·대기 Message 옮기기 규칙 없음 | ⑥ 「옮기기」 표 — 동치 행 합침, 비정상·이메일 보존(원문 대조 병행), 대기·대체 발송·대조 시험 |
| B12 | M0.1과 설정 오류·정책 매핑이 다름 | ① 「설정 오류」 `KitConfigError`(갈래 밖) 표 + 「공개 조회 매핑」, M0.1 첫 단락·② 단계·경계 문단·`RegistryConflict`·`UnknownKey` 함께 고침(C9) |
| F1 | 오류 입구 누락(미들웨어·MCP·웹훅·OAuth) | ① 「오류 규칙의 입구」 표 |
| F2 | MCP 인자·challenge·확인 거부 감사가 묻힘 | 같은 표 — 인자 파싱 -32602 유지, `ScopeChallenge` 403 challenge, `ConfirmRejected` 감사 `denied`, `tool_result`의 `audit` |
| F3 | 분류 대조가 code 집합만 | ① 계약 대조 시험(클래스·직접 응답 AST·동적 code·벡터), `MessageNotQueued`·LMS 둘·`origin_forbidden` 놓음, `TenantMismatch` 보안·`AiBudgetExceeded` `extra` |
| F4 | ImportJob 복귀·purge, RuleRun skipped | ② 「옮길 전이표」 실제 열거 + `revert`·`purge`(상태 불변)·`skipped`·`release`·호출 취소·부모 집계 |
| F5 | 정적 검사가 리터럴만 | ② 「상태 쓰기 정적 검사」 기본 거부 꼴 표(동적·`update_fields`·대량·raw·admin), 마이그레이션 표지, 부정 시험 |
| F6 | IP 분류·연결 재사용·특수 대역 | ③ 호스트 문법·한 번 정규화·허용 계열·전환 대역 거부·풀 없음·`getpeername` 확인·벡터 |
| F7 | 마감·크기 범위 모호 | ③ 단조 시계 하나로 DNS~본문, 단계 상한, 압축 거부, 흘림·느린 해석 시험 |
| F8 | S3·SMTP·PG·웹훅·health 약속 밖 | ③ 「관문 밖」 표(SMTP·S3 방어·시험), 입구 표에 health(`HEALTH`)·PG·웹훅 발송 행 |
| F9 | 스냅숏 키·수명·읽기 권한 | ④ 「스냅숏」 테넌트 키·토큰 복원·비동기·`read_scope` 숨김, 입구 표(admin 읽기 전용·마이그레이션 이력) |
| F10 | 구독 직접 효과·유일 충돌 경계 | ⑤ 실행 중 표지 `SubscriberSideEffect`·`subscribers.py` AST, savepoint + 같은 키 SELECT 판정, 연쇄 Outbox 고정 키 |
| F11 | 이벤트 11개 호환 벡터 | ⑤ 「옮길 것」 events.md 호환 칸(emit 자리·sender/kwargs·id·조건·순서·롤백·global) + 이벤트별 벡터, Y16 |
| F12 | 번호 계획과 접두사·길이 어긋남 | ⑥ 010 11자리·옛 휴대·지역·070·대표(17xx 거부)·050x, `canonical`(국내 전용은 RFC 3966), 데모 범위 |
| F13 | 길이·문자만으로 경계 판정 | ⑥ 정규화 전 문법(ASCII·구분자·Unicode 거부)·덩이 구조, 엑셀 숫자 보정 조건, `CellError` |
| F14 | 입구별 성공·거부·옛 값 계약 | ⑥ 입구 표에 성공·거부·옛 값 칸(`RawPhone`), email 채널·`OptOut` 쓰기/대조·`__in` |
| F15 | Y→X 의존·X03 등록부 셋·생성자 account | 6.2a X01 앞 Y03·Y16, X02 앞 Y13, X03에 `MACHINES`·`OPS`·`SUBSCRIBERS`, 생성자 `(options, *, account, transport=None)`(Y13은 `transport`, X01이 `account`), `Limits.HEALTH` |
| F16 | Y01·Y02가 너무 큼, 의존 빠짐 | 6.2b Y01–Y16으로 나눔(오류 3·전이표 6·전화 2·관문 2·설정 1·구독 2), `kit_outbox requeue`(Y06)와 `kit_events`(Y16) 소유 분리, Y14 → Y05, Y15 → Y14 |
| F17 | 공개 데모 실호스트 | main의 `demo.example.com`을 살림(병합 충돌에서 main 쪽), 이 판에 실호스트 없음 |
| N1 | 새 표 넷이라 적고 셋 | 「새 표 셋 — 과 별도 컬럼 마이그레이션」 |

**티켓 변화**: Y01–Y07 → Y01–Y16. X01·X02·X03 앞 티켓에 Y 더함.

### 리뷰 반영 기록 (7판 — M0.2 재리뷰 2판)

조율자 결정 — **범위를 대장 지시대로 되돌린다**: ① 전이표 대상은 `ImportJob`·`JobRun`·`AiRun`·`Outbox` 넷(`Proposal`·`RuleRun`·`Message`·`Payment`는 「후속」), 상태 직접 쓰기 검사도 넷에만 ② 임대는 합치지 않는다 — 열 이름·`attempts` 뜻 그대로, `transition`은 지금 조건을 WHERE에 넣는 얇은 층, `lease_gen`·drain 없음 ③ Outbox 재조회 의미는 지금 코드 그대로, 구멍은 「기존 결함」 ④ `OptOut`은 (tenant, recipient)·모든 광고 채널 그대로, 바뀌는 것은 정규화와 병합(비가역) ⑤ 처리 기록은 영속, `REPLAY_DAYS`(400일)는 수신 기한만 ⑥ AI는 과금 멱등을 약속하지 않는다 — 응답 잃은 호출은 미확정, 자동 재시도·대체 없음, 예약액 정산. 열린 질문 다섯: 400일은 수신 기한 / `ACCEPT_KINDS` 기본 mobile·채널별 명시·대체 재검사 / 옛 01x는 저장·대조 보존·새 발송 기본 거부 / 예산 초과는 `skip`만(`next_period` 후속) / drain 없음.

| # | 지적 | 처리 |
|---|---|---|
| B-1 | 조회 전용 재시도 단계 없음 — 일시 조회 실패 뒤 재발송 | 결정 ③ — ① 「워커 결과」에 지금 구별(만료 회수만 `lookup`)을 명시하고 벡터 둘로 고정, `lookup` 예외 행을 지금 동작대로. 구멍은 기존 결함 E1 |
| B-2 | Message 상태 결속 계약 없음 | 범위 밖으로 — 결정 ①(Message는 전이표 밖). ② 「Message 보존 계약」에 `SendHandler`·`failed()` 지금 동작을 벡터로 |
| B-3 | RETURNING으로 직전 상태·기한을 얻는 계약 없음 | ② `RETURNING` 안 씀 — 행 수만, 직전 상태는 잠금 조회(PG·MySQL) + guard, SQLite 경합 계약 |
| B-4 | `now` 획득 시점·발송 전 재확인 없음 | 결정 ② — ② 「임대 — 바꾸지 않고 적어 둔다」의 `now` 칸·만료 경계 벡터, 구멍은 기존 결함 E2 |
| B-5 | drain 절차 없음 | 범위 밖으로 — 결정 ②(`lease_gen`·drain 없음) |
| B-6 | AiRun 예약·정산을 과금 멱등으로 취급 | 결정 ⑥ — ③ AI 입구 행 미확정, C10, M5 시험 |
| B-7 | credentials가 출처별로 정의되지 않고 머리만 | ③ 「자격증명(출처별 비밀 주입)」 — `Header`·`FormField`·`Signer`·`bearer`, 교차 출처 판정 먼저, 소셜·솔라피 입구 행 |
| B-8 | 영속이라면서 지움, `occurred_at` 안정성 | 결정 ⑤ — ⑤ 「보관·수신 기한」(삭제 없음, 기준 시각 `stable_occurred_at`/`received_at`) |
| B-9 | 다섯 키의 NULL·직렬화·유일 제약 | ⑤ 멱등 키 — 정규 직렬화 `event_key` NOT NULL 유일, 입구 표 「키 직렬화·NULL」(DB 셋) |
| B-10 | OptOut | 결정 ④ — ⑥ 「옮기기」 `OptOut` 행·`OptOutMerge`·비가역, C6, 대조 시험 |
| B-11 | 없는 행 FOR UPDATE + savepoint, 무결성 오류 뭉뚱그림 | ④ 전역 행 미리(마이그레이션·`E131`), 테넌트 행 DB별 upsert(`bulk_create(update_conflicts)`), 제약 이름 판정, MySQL 1213 → `Transient` |
| B-12 | 전역 변경이 모든 테넌트 fallback에 닿는데 키 하나만 표시 | ④ 「쓰기 뒤」 — 스냅숏 전체 버림, 중첩·자식 task 전파, 커밋·롤백·중첩·자식 시험 |
| :436 | `invalid_token` 세 튜플 | ① 세 튜플 행·클래스 쌍 공유 허용·경계 벡터 셋 |
| :411 | 변환기가 KitError만, bind 시험 | ① 「공개 경계의 설정 오류 처리」 — 경계마다 포착·정제·알림, MCP `isError` 유지(`-32603`으로 안 바꿈), 해석·기록 재조회·bind 매핑 따로 시험 |
| :463 | `readyz` 503·authorize 리다이렉트 오류 없음 | ① 입구 표 `probe`·`oauth-redirect` 행, 「비표준 오류 응답의 예외 규칙」 |
| :492 | 래퍼(`_json`·OAuth)를 규정 안 함 | ① 불변식 ⑤ — 래퍼 등록·생산 위치 고정·허용 상수·부정 시험 |
| :540 | purge·실제 간선 누락 | ② 넷의 실제 간선 전부(`purge_expired`: 만료 간선 + 끝 상태 행 상태 불변). `RuleRun.fire` skipped는 범위 밖(결정 ①), `SendHandler` sending → queued는 Message 보존 벡터 |
| :561 | 검사기 표에 임대 필드·간접 QuerySet | ② 보호 열은 상태 열뿐(임대 열은 헬퍼 소유), receiver 판정(별칭·인자·`getattr`) 시험 |
| :590 | 둘째 홉 거부와 첫 홉 효과 충돌 | ③ 리다이렉트 — 홉별 판단과 호출 단위 효과 분리, GET·HEAD만 추종 |
| :591 | DNS 스레드 상한 없음 | ③ 「해석 풀」 — 동시·대기열 상한, 포화 응답, 반복 지연 시험 |
| :615 | 재설정 메일은 동기, S3 어댑터 없음 | ③ 「SMTP — 두 경계」, S3 행은 K25로 |
| :641 | `system`이 CLI 한정인지, 마이그레이션 경계 | ④ 「신뢰된 쓰기 진입점」(`trusted_entry` — 명령·마이그레이션에서만), `migrate_values`(역사적 모델·고정 선언) |
| :693 | 구독자 정적 검사가 import만 | ⑤ 「구독자 효과」 — 효과 입구 셋의 가드(`GuardedBackend`·`E141`), 헬퍼 경유 시험, Outbox 완료와 처리 표 결속(`lookup`) |
| :710 | AiRun 신호 순서가 지금 계약과 다름 | ⑤ 「옮길 것」 — 지금 계약(정산 트랜잭션 안·커밋 전 신호) 보존, 구독은 커밋 뒤, 두 길 벡터 |
| :716 | 괄호·무구분 번호·`tel:` 입력 | ⑥ 문법 행(괄호 한 쌍·첫 덩이, 무구분 허용, `tel:`은 입력 아님), `from_canonical`, 왕복 시험 |
| :739 | 멱등 키가 원문, 입구 누락 | ⑥ `notify.send`·`queue_message`·대체 발송 입구 행 — `canonical` 키 + 옛 키 인정, 대기 행 키 불변, `invalid_phone` 최종 실패는 대체 0 |
| :897 | `next_period` 필드 없음 | ① `AiBudgetExceeded` 문단 — `skip`만, `next_period`·`on_budget_exceeded` 필드는 후속 |
| :1212 | X01이 고치는 솔라피 생성자의 의존 | 6.2a X01 ← Y14(솔라피 `transport`), X02 ← Y14(AI), `account`는 X01(솔라피)·X02(AI)가 더함 |
| :1180 | Y 티켓 집중도 과다 | 6.2b Y01–Y18로 다시 나눔(오류 4·전이표 4·전화 3·관문 3·설정 2·구독 2), 재큐 규칙은 Y07 소유 |
| :642 | 감사에 `track` | ④ 원자성 — 명시적 `audit.record_change`, 호출당 감사 1행, 감사 실패·바깥 롤백·미설치 시험 |
| :719 | 050x 길이·`ACCEPT_KINDS` 모순 | ⑥ 050x 11–12자리, 채널 정책 우선순위(채널별 → `*` → mobile)·벡터 |
| N(:530) | 내부 이슈 번호·비공개 명칭 | ②에서 내부 이슈 참조를 지우고 요구사항을 본문에, 2.1–2.3 제목과 본문의 비공개 프로젝트 명칭을 일반 이름으로 |

**티켓 변화**: Y01–Y16 → Y01–Y18. 빠진 것: 옛 Y08(`Proposal`·`RuleRun`)·Y09(`Message`) — 후속. 나뉜 것: 오류 이전(MCP·워커), 상태 쓰기 이전(Outbox·JobRun / ImportJob·AiRun), 전화 알림(발송 / `OptOut`), 관문 이전(인증 / AI·솔라피), 운영 설정(쓰기 / 읽기).

### 리뷰 반영 기록 (8판 — M0.2 재리뷰 3판, 마지막)

범위는 7판 그대로다(전이표 넷, 임대 그대로 #70, `OptOut` 의미 보존, `ProcessedEvent` 영속, AI 미확정). 기존 결함 E1–E3은 #80·#81·#82로 발행했고, 명세는 그 **지금 동작**을 보존한다 — 지금 코드보다 엄격한 조건도 동작 변경이므로 넣지 않는다. 줄 번호는 7판 tip 기준.

| # | 지적 | 처리 |
|---|---|---|
| :513 | `ImportJob` finish/revert/fail에 committing 필터 — 늦은 확정 결과가 바뀜 | ② `Edge(ANY, …)` — 상태 조건 없이 PK만(지금 `job.save()`·`_release` 그대로), `expire`도 `ANY`(`purge_expired`의 PK 저장). 주인 검사는 #82 |
| :523 | 간선 하나에 도착 하나 vs 여러 도착, `ImportJob` initial 누락, `AiRun` 정산 조건 | ② 도착 상태별 간선(`close_ok`·`close_failed`, `settle_ok`·`settle_refused`·`settle_error`), `ImportJob` `initial={"validated"}`(코드에 없는 `validate` 간선 뺌), `AiRun` 정산은 `ANY` + `settled_at IS NULL` |
| :529 | SQLite 경합 해소 주장 불성립 | ② 「SQLite 지원 범위」 — 개발·단위 시험 전용, 경합 결과 약속 없음·재시도 넣지 않음, 경합 시험은 PostgreSQL·MySQL만(③④⑤ 시험·Y05·Y15·Y17·C8도) |
| :579 | 인스턴스 receiver 해석 없음 → 같은 앱 비대상 쓰기까지 막힘 | ② 「receiver 판정」 표 — 타입·생성 출처 추적(생성·조회 결과·`for`·주석·반환 주석), 대상 밖 경로(다른 모델·보호 열 안 닿는 리터럴 쓰기 통과), 거부는 해석 불가 + 보호 열 가능 쓰기만, `not-target` 표지 |
| :651 | MySQL에 `unique_fields` → `NotSupportedError` | ④ 원자성 — `supports_update_conflicts_with_target`로 가름, MySQL은 `unique_fields` 생략, 유일 색인이 정확히 둘인지 MySQL 마이그레이션 시험 |
| :646 | 전역 행 없음 기동 오류가 새 DB bootstrap을 막음 | ④ 저장 — 시스템 점검은 DB를 안 봄, `readyz`(503 `not_ready`)·`kit_check` `E131`에서 강제, 마이그레이션 전 `get()`은 선언 기본값 |
| :757 | 옛 키를 새 원문으로 다시 계산 → 모양 바꾼 재요청 중복 | ⑥ 정규 별칭 `default_alias` + 유일 제약, 기존 키 유지, 기존 행 채움(Y10), 두 모양 재요청·동시 요청 시험 |
| :594 | 출처 없는 비밀 목록, 토큰 폼·사용자 정보가 같은 전송기 | ③ 비밀마다 `to=Target(origin, method, path)`, bearer는 `bearer_to`(제공자 설정의 사용자 정보 끝점), 소셜 입구 행·시험 |
| :614 | 솔라피 lookup 요구 vs `can_lookup=False` | ③ 솔라피 입구 — 곧바로 `unknown`(지금 그대로), `status(provider_id)` 전달 상태 조회는 별개 계약 |
| :705 | 최초 `received_at` 저장 계약 없음 | ⑤ 보장 범위 ⓐ–ⓒ 명시(최초 수신 시각은 저장 안 함, 봉투의 `received_at`은 재시도·재큐 불변). 최초 수신 시각 표는 **후속** |
| :704 | Y17 효과 차단이 Slot에 기댐 | ⑤ Y17 시점 경계 — 전송기 `fetch`·`channel_for`·`provider`·`GuardedBackend`, 허용 메일 연결은 기본 연결 하나(`get_connection(backend=)`·`smtplib.SMTP` banned-api), Slot 가드는 X01·X02 |
| :554 | 일반 재큐와 이벤트 기한 검증의 소유자 갈림 | ② `outbox.requeue()` 한 길 + topic별 재큐 적격 훅 `requeue_check`(Y07), `core.event` 훅은 Y17 등록, Y18 두 CLI 같은 경로 |
| :539 | `JobRun` 임대 길이 대상 구분 | ② 임대 표 — 본문 있는 등록 작업 `LEASE_MARGIN + timeout`, 부모·미등록 `LEASE_MARGIN`만, Y07 벡터 |
| :569 | 「보호 열은 상태뿐」 vs Ops 전체 열 | ② 검사 머리 한 문장 — 전이표 넷은 상태 열, Ops 두 모델은 전체 열 |
| :1240 | X03·M0.1 목록에 새 셋 없음 | M0.1 Registry 표·옮길 것 표에 `MACHINES`·`OPS`·`SUBSCRIBERS`, X03 작업·실패 경로 칸 |
| :1213 | Y12·Y17 과함 | 번호 유지, 각 행에 구현 묶음 ⓐ–ⓔ(Y12)·ⓐ–ⓓ(Y17)과 완료 순서 |
| :74 | 내부 앱 명칭·경로 | §0·§2.1–2.4·§3·M0·M2·M3·K08·K09·§8·§11의 내부 고유명·경로를 일반 이름으로(공개 API 호스트는 그대로) |
| :1292 | 합계에 Y 18개 빠짐 | 6.5 끝 합계 68, 6.2a·6.2b 번호와 실행 차례의 뜻 |
| Y04 | E1 회귀 | Y04 행 — 만료 회수 `lookup` 일시 예외 → `pending` → 다음 집기 `lookup` 0·`send` 1 |
| Y07 | E2 회귀 | Y07 행 — 임대 넘긴 두 번째 행 재확인 없이 실행, 재집기 전·후 마감 쓰기 1행·0행 |
| Y08 | E3 회귀 | Y08 행 — PostgreSQL, 늦은 첫 확정의 줄 쓰기·최종 상태·동기 신호가 지금과 같음 |
| Y11 | OptOut | Y11 행 — 가장 이른 일자·병합 이력·모든 광고 채널 같은 거부 |
| Y14 | AI 미확정 | Y14 행 — `FakeNetwork` 끊김을 실행 경계까지, 호출 1·정산 1·`provider_uncertain`·503 |
| 닫힘 확인 | 새 모순 4 → 고침 | :114 총칙에 전이 경합 시험은 PostgreSQL·MySQL 두 백엔드, :528 `ANY`는 출발 상태 조건만 생략·비상태 조건(`settled_at IS NULL` 등) 유지, :608 자격증명 우선 판정 뒤 일반 출처 거부, :306 선언 `ops_setting`과 조회·갱신을 가르고 `unknown_setting`은 갱신 입구 |

**후속(범위 밖)**: 최초 수신 시각 표(:705) — 키·동시 최초 수신·보관을 정하려면 새 영속 표가 필요해 이번 범위(새 표 넷)를 넓힌다.

**티켓 변화**: 번호·수 변화 없음(Y01–Y18). Y07·Y08·Y10·Y12·Y17·Y18·X03 행 내용, 합계 68.

### 리뷰 반영 기록 (9판 — M15 커머스 적대 리뷰 1판)

범위는 M15 설계(상품·옵션·주문)뿐이다. 코드는 없고 새 기능(쿠폰·배송·구독·비회원 장바구니)도 더하지 않았다. 조율자 결정 다섯(취소 뒤 늦은 결제는 삼키지 않고 시스템 전액 환불(→ 10판에서 뺌), 환불 때 재고 자동 복원 없음, 시스템 환불은 세 예외만(→ 아래 10판에서 범위 밖으로 뺌), `paid` 뒤 되돌림은 환불뿐, 앱 이름 `kit_commerce`·§6.3b 유지)은 해당 줄에 「조율자 결정」으로 표시했다. 줄 번호는 이 판 tip 기준.

| # | 지적 | 처리 |
|---|---|---|
| B1 | `pay` 0행을 삼켜 취소 뒤 늦은 결제가 사라짐 | :1162 「멱등」 0행이면 주문을 다시 읽어 넷으로 가름(중복·`late_pay`·추가 결제·`NeedsHuman`), :1158 `late_pay` 간선(`cancelled → refund_required`, 재고 차감 없음), :1164 시스템 전액 환불(→ 10판에서 뺌 — 지금은 `refund_required` + 운영자 알림), C06(:1354) 결제 대 취소 경합 시험 |
| B2 | 한 주문의 다른 결제를 중복과 구별 못 함 | :1158 `Order.payment_id` 결속·`pay`는 `payment_id IS NULL`만, :1162 ⓐ 같은 id만 중복·ⓒ 다른 id는 추가 결제 → 시스템 전액 환불·:1164 고정 멱등 키(→ 10판에서 뺌 — 지금은 알림만) |
| B3 | 부분 환불 완료가 주문 전체를 `refunded`로 만듦 | :1166 부분 환불을 환불 진입(M9 정책 훅)에서 거부, :1167 완료 구독자가 결속 결제 확인·완료 환불 합계 = 결제 금액일 때만 `refund` 간선 |
| B4 | 환불 사건이 결제 사건보다 먼저 와도 수렴하는가 (10판에서 대체됨 — 2판 리뷰 범위 줄임) | :1166 ③ 주문 상태로 환불 시작을 문지기(결속 결제 없으면 거부), :1167 순서가 뒤바뀌면 `Conflict`(곧바로 dead)가 아니라 `Transient` Outbox 재시도, 끝내 안 맞으면 M9 정본 대조, :1176·C05(:1353) 시험 |
| B5 | 환불과 이행이 겹침 (→ 10판에서 `refunding` 없이 정책 훅 + `fulfill` 환불 검사로 바꿈) | :1158 `refunding` 상태·`refund_start`/`refund_fail_*`/`refund` 간선, :1166 같은 주문 잠금 안에서 `fulfilled`는 PG 호출 전 거부·`failed`는 `paid` 또는 `refund_required`로 복귀·`unknown`은 `refunding` 유지, :1047 M9 `payments.refund.failed`, C06(:1354) |
| B6 | 수량 양의 정수·같은 SKU 줄 합산 | :1157 「주문 생성 입력」 — 0·음수·정수 아님·`bool` 거부, 같은 SKU 줄은 합산, C01(:1349)·시험 기준(:1176) |
| B7 | C07 멱등 키·최종 효과 판정 | :1170 `push_stock(sku, stock, revision)`·(SKU id, `stock_revision`) 멱등 키·보낼 때 최신 재고 읽기, C07(:1355) 호출 횟수가 아니라 최종 효과로 판정 |
| 고칠 것 | MySQL CHECK 근거 | :1160 조건부 UPDATE가 1차·CHECK는 2차 안전망, MySQL CHECK 집행은 8.0.16부터·키트 하한 8.0.17(`kit_core.E161`), C03(:1351) |
| 고칠 것 | C05 환불 `failed`·`unknown` 처리 (10판에서 대체됨 — 2판 리뷰 범위 줄임) | :1166 `failed` 복귀·`unknown`은 M9 재조회로 확정, C05(:1353) 응답 유실 뒤 재요청해도 PG 취소 1회 시험 |
| 고칠 것 | 롤백 범위·커밋 경계 (환불 Outbox 부분은 10판에서 대체됨 — 2판 리뷰 범위 줄임) | :1161 세이브포인트까지만 롤백, 전이·환불 Outbox·`ProcessedEvent`는 한 트랜잭션으로 함께 커밋, C05(:1353)·:1176 둘째 SKU가 모자란 시험 |
| 고칠 것 | 구독자가 읽는 것 | :1161·:1167 id 봉투 → M9 `Payment`·`Refund` 읽기 전용 조회·봉투·결제·주문 테넌트 일치·`ord:` 아닌 결제 무시 |
| 사소 | SKU id 순서는 교착을 줄일 뿐 | :1160 교착·잠금 시간 초과는 재고 부족과 구별해 `Transient` 재시도, C03(:1351) 교착 시험 |

**조율자 결정 반영**: 환불 때 재고 자동 복원 없음(:1159·:1176 환불 사건 재전달에도 재고 그대로), 시스템 환불은 세 예외만(:1164 — 10판에서 범위 밖으로 뺌), `paid` 뒤 되돌림은 환불뿐(:1158), 앱 이름·§6.3b 유지.

**새 열린 질문**: `cancelled`를 끝(DONE)이 아닌 OPEN으로 둠(M0.2 ②가 끝 상태에서 나가는 간선을 `manual=True`로만 허용), M9 이벤트 줄에 `payments.refund.failed` 한 줄 추가(→ 10판에서 뺌. 없으면 `refunding → paid` 복귀를 알 수 없다 — 대안은 M9 정책 훅의 결과 콜백), 시스템 환불이 M3 `approval="human"` 도구를 거치지 않고 서비스 함수 경로를 쓰는 점(→ 10판에서 뺌), 같은 SKU 줄은 거부 대신 합산.

**티켓 변화**: 번호·수 변화 없음(C01–C08, 합계 76). C01·C03·C05·C06·C07 행 내용.

### 리뷰 반영 기록 (10판 — M15 커머스 적대 리뷰 2판, 범위 줄임)

범위는 M15 설계뿐이다. 코드는 없고 새 기능도 더하지 않았다. 남은 막힘이 모두 「키트가 스스로 시작하는 시스템 환불」과 그 실패·재시도·`refunding` 상태에서 나와서, 이 길을 1판에서 뺐다(**조율자 결정 — 2판 리뷰로 범위 줄임**, :1164·:1456). 1판 환불 모델: 키트는 환불을 시작하지 않고(`oversold`·`late_pay` → `refund_required` + 운영자 알림, 추가 결제 → 알림만) 운영자가 M9 환불 도구로 환불하며, 직렬화는 M9 환불 정책 훅 + `Order` 행 잠금 + `fulfill`의 환불 검사로 한다. 줄 번호는 이 판 tip 기준.

| # | 지적 | 처리 |
|---|---|---|
| 막힘 1 | 확정 실패한 시스템 환불을 같은 키로 재시도하면 M9가 기존 `failed`를 돌려줘 실제 환불이 다시 시작되지 않음 | 사라짐 — 시스템 환불·고정 멱등 키가 없다(:1164). `failed` 뒤 재환불은 운영자의 새 요청이다(:1166) |
| 막힘 2 | 환불 실패 구독자가 `refund_origin`만으로 되돌리면 추가 결제 B의 실패가 결제 A의 진행 중 환불을 풀어 `refunding → paid` | 사라짐 — `refunding`·`refund_origin`·`refund_start`·`refund_fail_paid`·`refund_fail_required`와 M9 `payments.refund.failed` 추가를 모두 없앴고(:1158·:1047) 환불 `failed`는 주문을 바꾸지 않는다(:1166) |
| 고칠 것 3 | 결속 전(`payment_id=NULL`) 환불 완료 사건 무시와 「순서가 뒤바뀌어도 같은 최종 상태」 시험(:1176·C05)이 어긋남 | 고침 — 정책 훅이 결속 전 결제의 환불을 PG 호출 전에 거부하고(:1166) 구독자는 NULL `payment_id`를 무시하며(:1167), 시험을 「훅이 결속 전 환불을 거부」로 바꿨다(:1176·:1354) |
| 고칠 것 4 | 「M9 재조회가 `unknown`을 반드시 `completed`·`failed`로 확정한다」는 약속이 `reconcile_refunds`(못 정하면 남기고 24시간 뒤 알림)보다 강함 | 고침 — 문구를 지우고 `unknown`은 M9 그대로(PG 취소 합계로 재조회, 못 정하면 남고 24시간 뒤 알림), 그동안 `fulfill` 거부(:1166·:1176) |
| 파생 | 1판 B2 ⓒ(추가 결제의 시스템 환불)·B4(`Transient` 순서 재시도)·B5(`refunding` 상태) | 같은 줄임의 결과 — 추가 결제는 알림만(:1162), 순서 재시도는 훅 거부로 대체(:1167), 환불·이행 경합은 훅 + `fulfill` 검사(:1166·C06 :1355) |

**환불 정책 훅 트랜잭션 확인**: `request_refund`의 `transaction.atomic()`(`payments/service.py:688`) 안, `Payment` `FOR UPDATE`(:689) 뒤, 새 환불 갈래의 가능액 확인(:709–712) 뒤·`Refund(reserved)` 생성(:714–723) 앞 — 멱등 재요청 갈래(:692–699)에는 불리지 않고 예외는 전체를 롤백한다. 지금 M9 코드에 정책 호출은 없어서 C05가 더한다(:1166).

**새 열린 질문**: ① M9 환불 정책 훅의 시그니처(입력: 잠긴 `Payment`·금액·요청자, 출력: 거부 예외)는 C05에서 정하고 M9 규약에 한 줄 더한다 — 지금은 위치만 확정. ② 운영자 알림 길은 감사 + 운영 로그(+ `oversold`·`late_paid` 이벤트)뿐이고 추가 결제에는 이벤트가 없다 — 메일·채널 알림이 필요하면 별도 결정. 1판 열린 질문 중 `payments.refund.failed` 추가·`refunding` + `unknown`은 **뺌**(범위 줄임으로 없어짐), 정책 확장 계약은 위 ①로 바뀜. `cancelled` OPEN·같은 SKU 줄 합산은 그대로 유효하다.

**티켓 변화**: 번호·수 변화 없음(C01–C08, 합계 76). C01(전이표 여섯·여섯, `refund_origin` 제거)·C05·C06 행 내용.


### 리뷰 반영 기록 (11판 — M15 커머스 적대 리뷰 3판, 통과)

2판 항목 4/4 닫힘 · 새 막힘 0 · 고칠 것 1 · 사소 1.

| # | 지적 | 처리 |
|---|---|---|
| 고칠 것 | `unknown` 환불의 24시간 알림 보장이 M9 구현(`payments/service.py:924`, 결제 상태 `UNSETTLED`일 때만)과 어긋남 | **조율자 결정** — 보장을 낮추지 않고 C05 완료 조건에 M9 알림 조건 고침(`paid` 결제의 `unknown` 환불도 24시간 뒤 알림)과 그 시험을 넣음(:1166·C05) |
| 사소 | 앞 반영 기록 줄(9판 B4·`failed` 복귀·환불 Outbox)에 대체 표시 없음 | 해당 줄에 「10판에서 대체됨」 표시 |
