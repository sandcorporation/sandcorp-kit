# core — 테넌트·주체·목록·오류

벡터: [`vectors/core/`](../vectors/core/).
Outbox·워커는 「Outbox·워커」 절. HTTP 규약: [`openapi/core.yaml`](../openapi/core.yaml).

## 설정

```python
SANDCORP_KIT = {
    "TENANCY": "single",          # single | multi. 다른 값은 시스템 점검 오류 kit_core.E003
    "URL_NAMESPACE": "api-1.0.0",  # 「HTTP(django-ninja)」 URL 되짚기. 생략하면 하나뿐인 마운트를 고른다
    "TENANT_RESOLVERS": [...],    # 생략하면 token → header → subdomain
    "TENANT_DOMAIN": "academy.test",  # 서브도메인 해석의 바탕. 없으면 서브도메인 해석 끔
    "OUTBOX_MAX_LAG": 600,        # 초. 이보다 오래 밀린 pending 행이 있으면 /readyz 503
    "CLOCK": "sandcorp_kit.core.clock.SystemClock",  # 「시각」
    "IDS": "sandcorp_kit.core.ids.SystemIds",        # 「식별자·난수」
    "OUTBOUND": {                 # 「안전한 외부 HTTP」
        "ALLOW": [],              # 사설 주소·http 를 허용할 정확한 출처(`scheme://host:port`) — configured 전송기에만
        "RESOLVER_THREADS": 8,    # 공유 해석 풀 동시 실행 상한(= 끊긴 해석 스레드 누수 상한)
        "RESOLVER_QUEUE": 32,     # 대기 상한. 넘치면 OutboundFailed(resolve, none, saturated)
    },
    "EVENTS": {"REPLAY_DAYS": 400},  # 「구독」 수신 기한(일)
    "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",  # 「구독」 GuardedBackend 안의 원래 백엔드
    "SLOTS": {"notify.channel": {"email": "smtp"}},  # 「확장」 자리 → (키 →) 어댑터 이름·계정
    "ADAPTERS": {},               # 「확장」 자리 → 어댑터 → 별칭 → {ID, OPTIONS}
    "DEMO_MODE": False,           # 「확장」 공개 데모 — fake 어댑터만
    "ALLOW_FAKE": False,          # 「확장」 데모 아닌 프로세스에서 fake 허용(개발)
    "TESTING": False,             # 「확장」 시험 — override·isolated() 를 열고 fake 허용(키트 conftest 가 채운다)
}
# 상태 백엔드는 Django 설정 이름이다(`SANDCORP_KIT` 안이 아니다): KIT_STATE_BACKEND·KIT_STATE_BACKENDS·KIT_STATE_REDIS_URL·KIT_STATE_REDIS_PREFIX — 「상태 백엔드」
```

## 데이터 모델

### Tenant

| 필드 | 형 | 규칙 |
|---|---|---|
| `id` | ULID 문자열(26자) | 기본 키 |
| `slug` | 문자열(≤63, 슬러그) | 고유. 서브도메인·`X-Tenant`·토큰 claim `tenant` 의 값 |
| `name` | 문자열(≤200) | |
| `status` | `active` · `suspended` | `suspended` 면 모든 요청 403 `tenant_forbidden` |
| `settings` | JSON 객체 | 기본 `{}` |

단일 모드의 기본 테넌트는 slug `default` 다. 처음 쓸 때 만든다.

### Membership

| 필드 | 형 | 규칙 |
|---|---|---|
| `tenant` | Tenant FK | |
| `user_id` | 내부 사용자 id | (`tenant`, `user_id`) 고유 |
| `status` | `invited` · `active` · `disabled` | 기본 `invited`. 역할은 perm 이 붙인다 |
| `disabled_at` | 시각 또는 null | 마지막으로 `disabled` 로 저장한 때(되살려도 남는다). perm 의 초대 링크가 읽는다 |

### Principal

모든 서비스 함수의 첫 인자. 바꿀 수 없는 값이다.

| 필드 | 형 | 규칙 |
|---|---|---|
| `iss` | 문자열 | 세션 주체는 `kit:session`, 토큰 주체는 발급자 |
| `sub` | 문자열 | 발급자 안의 주체 id. 세션 주체는 내부 사용자 id |
| `user_id` | 문자열 또는 null | 내부 사용자. **사람 동일성 판단은 `sub` 가 아니라 이것으로 한다** |
| `client_id` | 문자열 또는 null | OAuth 클라이언트 |
| `kind` | `user` · `client` · `ai` · `system` · `job` | |
| `via` | `web` · `api` · `mcp` · `ai` · `job` · `import` · `cli` · `migration` | `cli`·`migration` 은 관리 명령·데이터 마이그레이션의 `system` 주체(`core.ops.system_principal`) |
| `tenant_id` | 문자열 또는 null | 문맥 테넌트 |
| `membership_id` | 정수 또는 null | 문맥 테넌트의 멤버십 |
| `scopes` | 문자열 집합 | 실효 스코프(와일드카드 그대로). perm 이 채운다 — 비교는 「스코프 문법」대로만 |
| `display` | 문자열 | 사람용 이름 |

## 테넌트 문맥

`current_tenant()` / `with_tenant(t)`. 다중 모드에서 문맥이 없으면 `tenant_required`, 단일 모드는 기본 테넌트.

### 요청 해석(다중)

1. 해석기가 후보를 **모두** 모은다: 토큰 claim `tenant`(인증 층이 검증한 claim) · 헤더 `X-Tenant` · 서브도메인 `<slug>.<TENANT_DOMAIN>`. 값은 모두 slug.
2. 후보 값이 둘 이상이면 **400 `tenant_mismatch`**. 테넌트를 찾기 전에 판정한다(먼저 잡힌 것을 쓰지 않는다).
3. 후보가 없으면 문맥 없이 진행한다. 테넌트 행에 닿으면 400 `tenant_required`.
4. 없는 slug, 또는 `suspended` 테넌트 → **403 `tenant_forbidden`**(둘을 구분하지 않는다).
5. 세션 사용자는 그 테넌트에 `active` 멤버십이 있어야 한다. 없거나 `invited`·`disabled` → **403 `tenant_forbidden`**.

### 요청 해석(단일)

후보를 보지 않고 기본 테넌트를 쓴다. 세션 사용자는 멤버십이 없어도 되지만, 있는데 `active` 가 아니면 403 `tenant_forbidden`.

벡터: `vectors/core/tenant-resolution.json`.

## TenantScoped

`tenant` FK 를 가진 모델. 격리 경계는 「교차 테넌트 FK 가 생기지 않는다」는 불변식과 명시적 조회 길이다.

| 길 | 규칙 |
|---|---|
| 기본 매니저 | 문맥 테넌트로 거른다. 문맥이 없으면 `tenant_required`. 역참조·M2M 관리자·JOIN 필터도 이것을 쓴다 |
| base 매니저 | **거르지 않는다**(정방향 FK 접근이 쓴다). 위 불변식이 정방향 FK 를 같은 테넌트에 묶는다 |
| 저장 | 테넌트가 비면 문맥 테넌트로 채운다. 문맥과 다른 테넌트, 다른 테넌트 행의 id 를 덮어쓰기, 다른 테넌트 행을 가리키는 FK 는 `cross_tenant_reference` |
| `get_scoped(model, id)` | 직접 ID 조회의 유일한 길. 다른 테넌트 id 는 `not_found`(없는 것과 같다) |
| `scoped_update(qs, **values)` | `QuerySet.update` 대신. 문맥 테넌트 행만, FK 값은 같은 테넌트 행만, 테넌트 변경 거부 |
| `scoped_bulk_update(model, objs, fields)` | `bulk_update` 대신. 모든 행이 DB 에서 문맥 테넌트 것이어야 하고 FK 대상도 같은 테넌트 |
| `Model.unscoped(reason=…)` | 관리자 전용 우회의 유일한 길 — 테넌트로 거르지 않는 QuerySet(문맥 없어도 된다). `reason` 이 비면 `invalid_args`. 부를 때마다 감사 변경 기록 `core.unscoped` 1건(`target_type`=모델 라벨, `meta.reason`). `kit_audit` 이 없으면 설정 오류 |
| `scoped_bulk_create(model, objs, *, ignore_conflicts=False)` | `bulk_create` 대신. 테넌트가 비면 채우고, 다르면 거부, FK 대상 검사. `ignore_conflicts` 는 유일 충돌을 무시(이미 있으면 만들지 않는다) |
| `raw()`·`extra()`·`RawSQL` | 금지 |

FK 대상 검사는 대상 행의 테넌트를 DB 에서 다시 읽어 비교한다(메모리의 객체를 믿지 않는다).
검사 대상은 `tenant` FK(→ `Tenant`)를 가진 모든 모델로 가는 FK다 — `TenantScoped` 뿐 아니라 `Membership` 도.
대상의 `tenant` 가 null 일 수 있으면(전역 행) 테넌트 없는 행도 받는다.

### tenant FK 가 있는 비 TenantScoped

아래 모델은 `tenant` FK 를 갖지만 `TenantScoped` 가 아니다. 기본 매니저가 문맥 테넌트로 거르면 안 되는 자리에서 읽히기 때문이다. 이 모델들의 조회는 코드가 `tenant_id` 를 직접 건다. 다른 테넌트 행을 가리키는 FK 검사(위)는 이들에게도 걸린다.

| 모델 | 까닭 |
|---|---|
| `Membership` | 요청 해석이 테넌트 문맥을 세우기 전에 읽는다 |
| `Outbox`·`JobRun` | 워커가 문맥 없이 여러 테넌트 행을 잡고, 행의 테넌트로 문맥을 연다. 테넌트 없는 행(tenant 비움)도 있다 |
| `WebhookEndpoint` | 대행사 웹훅의 URL id 가 테넌트를 정한다 — 찾기 전에는 문맥이 없다 |
| `Role` | 전역 행(tenant 비움)과 테넌트 행을 함께 읽는다 |
| `AuditEvent` | 테넌트 없는 보안 기록이 있고, 사슬 검증이 테넌트를 가로질러 읽는다 |
| `ClientRoleAssignment`·`AuthorizationCode`·`Consent`·`RefreshTokenFamily`·`GrantVersion` | 인가 서버 끝점(토큰·동의)이 테넌트 문맥 밖에서 클라이언트·코드로 찾는다 |

ai 제안의 대상(`actions.fetch_target`)이 이런 모델이면 문맥 테넌트 행과 전역 행만 본다. 다른 테넌트 행은 없는 것과 같다(실행 직전 `target_changed`).

### 정적 검사 `tools/check_tenancy.py`

| 규칙 | 막는 것 |
|---|---|
| T000 | 까닭 없는 `# check_tenancy: allow`(`—`/`-` 뒤 글자가 없음) |
| T001 | `raw()`·`extra()`·`RawSQL`(`import RawSQL as <별칭>` 포함)·`.cursor()`·`query.add_extra()`·`Func`/`Aggregate`/`Transform`(과 검사하는 파일의 하위 클래스)의 `template`(인자·클래스 속성)·DB-API 연결 `connection.connection`·`connections[…].connection` |
| T002 | `_base_manager`·`_meta.base_manager` 직접 사용 |
| T003 | `update(<FK>=…)`·`update(<FK>_id=…)`·`update(tenant=…)`·`update(**값)`·`bulk_update()`·`bulk_create()` |
| T004 | `.objects.get(pk=|id=)`·`get_object_or_404()` |

T001–T003 의 금지 이름(`RawSQL`·`raw`·`extra`·`cursor`·`add_extra`·`_base_manager`·`base_manager`·`bulk_update`·`bulk_create`)은 문자열 상수로 꺼내도(`getattr(x, "<이름>")`·`attrgetter`·`methodcaller`) 잡는다.
`tests` 폴더와 `test_*.py` 는 건너뛴다. 꼭 필요한 줄은 끝에 `# check_tenancy: allow — <까닭>`.

### 시스템 점검

| id | 내용 |
|---|---|
| `kit_core.E001` | `TenantScoped` 모델의 기본 매니저가 `TenantManager` 가 아니다 |
| `kit_core.E002` | base 매니저가 거른다(`Meta.base_manager_name`) |
| `kit_core.E004` | `TenantManager` 가 아닌 매니저가 하나라도 있다(두 번째 `models.Manager()` 포함) |
| `kit_core.E003` | `TENANCY` 값이 `single`·`multi` 가 아니다 |
| `kit_core.E161` | MySQL 8.0.17 미만에 연결돼 있다(`Tags.database` — `check --database`·`migrate`). 외부 식별자 열(`kit_auth.0006`)의 NO PAD 이진 collation 이 없다. MariaDB·PostgreSQL·SQLite 는 해당 없음 |
| `kit_core.E171` | `BlindIndexField` 의 원본 열이 `EncryptedField` 가 아니다 |
| `kit_core.E172` | `EncryptedField` 를 쓰는 모델이 있는데 `cryptography` 가 없다(extras `privacy`) |
| `kit_core.E173` | 암호화 키 묶음 설정이 틀렸다(키 없음·형식·묶음 id 겹침). 키 값은 메시지에 없다 |
| `kit_core.W181` | `SANDCORP_KIT` 에 지금은 읽지 않는 옛 키가 남아 있다(`AUTH.HTTP_TRANSPORT`·`AI.PROVIDERS`·`NOTIFY.CHANNELS`). 경고 없이 무시되던 것을 알린다. 설정만 읽는다 |
| `kit_core.E191` | 키트 Router 를 붙인 `NinjaAPI` 에 `install(api)` 가 없다(「HTTP(django-ninja)」). `ROOT_URLCONF` 의 URL 만 읽는다 |
| `kit_core.E201` | `KIT_STATE_BACKEND` 가 `db`·`redis`·`memory` 가 아니다(「상태 백엔드」) |
| `kit_core.E202` | `KIT_STATE_BACKENDS` 가 `{포트: 백엔드}` dict 가 아니거나 포트(`refresh`·`lock`·`cache`)·백엔드 이름이 틀렸다 |
| `kit_core.E203` | 어느 포트가 `memory` 인데 `DEBUG` 가 꺼져 있다 |
| `kit_core.E204` | 어느 포트가 `memory` 인데 다중 프로세스가 감지됐다(`WEB_CONCURRENCY`·`UWSGI_PROCESSES`·`GUNICORN_CMD_ARGS`·서버 실행 인자의 워커 수 2 이상·uwsgi `numproc`) |
| `kit_core.E205` | 어느 포트가 `redis` 인데 `redis` 패키지가 없다(extras `redis`) |
| `kit_core.E206` | 어느 포트가 `redis` 인데 `KIT_STATE_REDIS_URL` 이 없다 |
| `kit_core.E141` | 기본 메일 연결(5.2–6.0 `EMAIL_BACKEND`, 6.1 `MAILERS` 의 모든 별칭)이 `sandcorp_kit.core.mail.GuardedBackend` 가 아니다, 또는 `SANDCORP_KIT["EMAIL_BACKEND"]` 가 `GuardedBackend` 자신이다(「구독」). 설정만 읽는다 — 빈 DB 의 `migrate` 를 막지 않는다 |

벡터: `vectors/core/tenant-isolation.json`.

## 필드 공개

규칙은 **모델 필드**에 붙는다. 목록·(뒤 티켓의) MCP 모델 도구·엑셀·감사 직렬화가 같은 규칙을 읽는다.
privacy 의 마스킹은 이 위에 얹는 추가 층이다 — 규칙 `FieldRule.pii`(종류), 코어 훅 `PiiPolicy`, 규약은 spec/modules/privacy.md. 읽기 스코프가 먼저 걸리고, 읽을 수 있는 필드만 마스킹이 걸린다. 설치하지 않으면 표시는 아무 일도 하지 않는다.

| 규칙 | 뜻 |
|---|---|
| 허용 목록 | 출력·검색·필터·정렬·집계는 목록 정의에 적은 필드만(기본 거부) |
| `read_scope` | 주체가 이 스코프를 **가지지**(와일드카드 포함, spec/modules/perm.md 「스코프 문법」) 않으면 필드를 **읽을 수 없다** |
| `legal_basis` | 법령명·조문. `pii="rrn"` 은 이것이 있어야 선언된다(spec/modules/privacy.md) |
| `secret` | 누구도 읽을 수 없다. 목록 정의에 넣으면 정의 오류. `read_scope` 와 같이 두지 않는다 |

`secret` 필드는 로그에서도 지운다. 로그 필터 `sandcorp_kit.core.logs.RedactSecrets` 가 로그 레코드의
`args`(사전·순서열, 안쪽까지)·사전 `msg`·`extra` 에서 `secret` 필드 이름(설치된 모델 전체)과 `password` 키의 값을
`***` 로 바꾼다. 형식 문자열에 값을 직접 넣은 문자열은 알아볼 수 없으니 값은 인자로 넘긴다. 감사 기록은
`secret` 필드 값을 `["***","***"]` 로 남긴다(spec/modules/audit.md).

관계 경로(`student__phone`)는 **모든 마디**를 읽을 수 있어야 읽을 수 있다(끝 필드 포함).
읽을 수 없는 필드는

- 출력에서 키째 빠진다(`null` 이 아니다),
- `q` 검색 대상에서 빠진다 — 결과가 그 필드 값에 따라 달라지지 않는다,
- `filter[…]`·`sort`·`group_by` 에 쓰면 허용 목록 밖·없는 필드와 **같은** 400 `invalid_filter` 다(본문의 `message` 도 같다).

Django 선언:

```python
class Student(TenantScoped):
    kit_fields: ClassVar[FieldRules] = {
        "phone": FieldRule(read_scope="student.read_contact"),
        "access_code_hash": FieldRule(secret=True),
    }
```

## 목록 쿼리

### 목록 정의

| 항목 | 규칙 |
|---|---|
| `model` | 목록의 모델. 테넌트 모델이면 기본 매니저(문맥 테넌트)에서 시작한다 |
| `fields` | 출력 필드 경로. `id` 는 언제나 첫 키로 나간다 |
| `search` | `q` 대상 경로. 글자 필드만 |
| `filters` | 경로 → 허용 조회(`exact`·`in`·`gte`·`lte`) |
| `sorts` | 정렬 가능 경로 |
| `group_by` | 집계 가능 경로 |
| `default_sort` | `sort` 가 없을 때의 정렬(`sorts` 안). 생략하면 `id` 만 |

경로는 `__` 로 잇는 필드 이름이다. 정방향 FK(일대일 포함)만 거치고 끝은 실제 열이다 — 역참조·M2M 은 정의 오류다.
FK 로 끝나는 경로(`course`)의 값은 대상 행의 `id` 다.

### 요청

`GET <목록>?q=&filter[<경로>]=<값>&filter[<경로>__in]=a,b&sort=-a,b&page=1&page_size=50`

| 인자 | 규칙 |
|---|---|
| `q` | 앞뒤 공백을 뗀다. 비면 검색하지 않는다. 읽을 수 있는 검색 경로 가운데 하나라도 값을 포함(대소문자 무시)하면 맞는다. 읽을 수 있는 검색 경로가 하나도 없으면 맞는 행이 없다 |
| `filter[<경로>]` | 같은 값. 값은 필드 형으로 바꾸고, 못 바꾸면 `invalid_filter` |
| `filter[<경로>__in]` | 쉼표로 나눈 값 중 하나 |
| `filter[<경로>__gte]`·`filter[<경로>__lte]` | 그 값 이상·이하(기간·범위). 날짜시각 필드에 날짜만 주면 그날 0시(서버 시간대) |
| `sort` | 쉼표로 나눈 경로, 앞에 `-` 면 내림차순. 끝에 언제나 `id` 오름차순이 붙어 동률에서도 순서가 고정된다 |
| `group_by` | 쉼표로 나눈 경로. 있으면 항목 대신 집계를 낸다. `sort` 와 같이 쓰면 `invalid_filter`, `page`·`page_size` 는 쓰지 않는다 |
| `page` | 1 이상 정수. 기본 1. 끝을 넘으면 빈 `items` |
| `page_size` | 1–200 정수. 기본 50 |

위에 없는 인자, 같은 인자를 두 번 준 것, 형식이 틀린 `filter[` 키는 모두 `invalid_filter` 다.
틀린 인자는 **모두 모아** 한 번에 답한다: `fields` 의 키는 인자 이름(`filter[student__phone]`·`sort`·`page`), 값은 `["invalid_filter"]`.
필터·검색은 집계와 목록 모두에 먼저 적용한다.
`ListSpec.export_query(principal, params)` 는 같은 규칙으로 쿼리셋만 낸다(페이지 없음 — `page`·`page_size`·`group_by` 는 `invalid_filter`, 정렬 끝에 `pk`). 엑셀 내보내기(sheets)가 쓴다.

### 응답

```json
{"items": [{"id": 1, "status": "requested", "student__name": "가상 학생 김"}], "total": 4, "page": 1, "page_size": 50}
```

```json
{"groups": [{"key": {"status": "cancelled"}, "count": 1}, {"key": {"status": "requested"}, "count": 2}], "total": 3}
```

집계는 키 경로 오름차순이다. `total` 은 거른 뒤 행 수(집계는 `count` 의 합)다.

### keyset cursor(`ListSpec.run_keyset`)

MCP 목록 도구가 쓴다. 입력은 `q`·`filter[…]`·`sort`(HTTP 와 같은 허용 목록·필드 권한) + `cursor` + `limit`(1–200).

```json
{"items": [{"id": 1, "starts_at": "2026-03-01T01:00:00Z"}], "total": 3, "next_cursor": "eyJxIjoi…"}
```

- 정렬 키: `sort`, 없으면 `default_sort` 중 읽을 수 있는 것. 끝에 늘 `id`(같은 방향 없이 오름차순)로 동점을 가른다.
- NULL 은 오름·내림차순 모두 **끝**(`nulls_last`).
- `cursor` = `django.core.signing` 으로 서명한 `{"q": <쿼리 지문>, "v": <마지막 행의 정렬 키 값>}`(솔트 `sandcorp_kit.listing.cursor`).
  쿼리 지문은 `q`·`filter`·`sort` 의 정규 해시다. 사용자·테넌트는 묶지 않는다 — 값은 같은 쿼리로 읽을 수 있는 것뿐이고, 행은 늘 지금 주체의 범위로 다시 거른다.
- 다음 쪽이 없으면 `next_cursor = null`. `total` 은 cursor 와 무관한 거른 뒤 행 수.
- 서명이 틀렸거나(위조·변조) 다른 쿼리의 cursor, 정렬 키 수가 다른 cursor → `invalid_cursor`(400).

### 동시 변경

HTTP 쪽은 offset 쪽 넘김이라 넘기는 사이에 행이 더해지거나 빠지면 **중복·누락이 날 수 있다**.
MCP 쪽(K11·K12)은 같은 정의를 keyset `cursor` 로 감싸 정렬 키가 바뀐 행만 빠지거나 다시 보일 수 있다.

벡터: `vectors/core/list-query.json`, keyset cursor 는 `vectors/mcp/2025-11-25/model-tools.json`.

## HTTP(django-ninja)

키트의 HTTP 는 django-ninja 연산이다(extra `ninja = django-ninja>=1.7,<2`). ninja 는 HTTP 모듈만 import 한다 — 서비스·미들웨어·시스템 점검은 ninja 없이 적재된다.

```python
api = NinjaAPI()
install(api)                                     # sandcorp_kit.core.api
api.add_router("kit/audit/", router(principal_of))  # sandcorp_kit.audit.http
urlpatterns = [..., path("", api.urls)]          # 뿌리 마운트 — 앱 URL 뒤
```

- 경로는 `kit/…` 그대로다. `api/` 같은 접두 아래에 마운트하면 경로 접두를 쓰는 설정(보호 경로·사용량 경로)과 밖에 등록한 주소(웹훅·OAuth `redirect_uri`·MCP 자원·`.well-known`)가 함께 바뀐다.
- `install(api)` 는 키트 길에만 적용한다. 앱 길의 예외는 앱이 `api` 에 건 처리기(등록 순서와 무관)가 받는다.
- 앱이 `NinjaAPI` 의 renderer·parser 를 바꿨으면 키트 길에도 걸린다 — 그런 앱은 키트용 `NinjaAPI` 를 따로 만든다.
- 성공 응답의 JSON 인코딩은 renderer 의 것이다(기본 renderer 는 ASCII 밖 글자를 `\uXXXX` 로 낸다 — 값은 같다). 오류 응답은 UTF-8 원문이다.
- `/healthz`·`/readyz` 의 `HEAD` 는 문서에 싣지 않는 따로 연산이다(`operationId` 가 겹치지 않는다).

### 오류

오류 본문은 core.yaml `Error` 이고 **422 는 나가지 않는다**.

| 상황 | 응답 |
|---|---|
| `KitError` | 갈래의 상태·code·머리 그대로 |
| 칸이 틀림 | 400 `invalid_args`(필터면 `invalid_filter`). `fields` 의 code: 없음 `required`, 모르는 칸 `not_allowed`, 키트가 정한 code, 그 밖 `invalid`. 틀린 칸을 모두 싣는다 |
| JSON 이 아닌 본문 | 400 `invalid_args` 「JSON 본문이 필요하다」 |
| 객체가 아닌 본문(`[]`·`null`·`"a"`) | 400 `invalid_args` 「JSON 객체가 필요하다」, `fields: {}`. 빈 본문은 `{}` 다 |
| `ImproperlyConfigured` | 500 `internal_error` + 알림 |
| Django `ValidationError`·`Http404`·`PermissionDenied` | 400·404·403 키트 오류 |

`ATOMIC_REQUESTS` 이면 요청 트랜잭션을 되돌린 뒤 `TenantMiddleware` 가 답한다.

async 연산의 키트 오류는 이벤트 루프 밖(DB 스레드)에서 답한다 — 보안 기록이 DB 를 쓴다.

### 요청과 응답

- `auth` 는 본문 파싱·검증보다 먼저 돈다 — 권한이 없으면 본문이 틀려도 401·403.
- JSON 본문 Schema 는 strict(문자열 `"1"` 을 수로 받지 않는다). 질의·경로·머리·폼은 strict 가 아니다.
- 모르는·반복 질의 키를 거부하는 곳은 400 `invalid_filter`.
- 응답 Schema 에 없는 키가 나오면 실패하고, 조건부 키는 키째 빠진다.
- 모든 연산은 `auth`·`throttle=[]`·`response`·`operation_id`·URL 이름을 명시한다(앱 전역 설정을 물려받지 않는다).

### CSRF·405·모드 꺼짐

- 면제로 정한 길 밖의 unsafe 요청은 토큰이 없으면 403(Django `CSRF_FAILURE_VIEW`) — `CsrfViewMiddleware` 가 없어도. 405·404 보다 먼저다. Bearer 요청의 면제는 지금처럼 `CredentialBoundary` 가 한다.
- 선언하지 않은 메서드는 본문 없는 405 + `Allow`. 405 를 답하는 연산을 둔 길은 `seal(allow=)` 로 `Allow` 를 정한다(MCP 는 `POST`).
- 로그인 모드가 꺼진 길은 메서드와 상관없이 404.

### URL 되짚기

URL 이름은 `kit-*` 이고 API 네임스페이스(기본 `api-1.0.0`) 아래에 있다. `core.reverse.kit_reverse(name, args=None, kwargs=None, request=None, namespace=None)` 가 위에서부터 고른다.

1. 명시한 `namespace`.
2. 요청의 `resolver_match.namespace`(그 이름이 거기 있을 때).
3. `SANDCORP_KIT["URL_NAMESPACE"]`(중첩이면 `outer:api-1.0.0`).
4. 그 이름이 있는 네임스페이스가 하나뿐이면 그것.

1·3 의 네임스페이스에 이름이 없거나 후보가 없으면 `NoReverseMatch`, 후보가 여럿이면 후보를 적은 `ImproperlyConfigured`.

## Outbox·워커

커밋 뒤에 할 외부 효과(메일·문자·대행사 호출). 전달 보장은 **최소 한 번**.

### `Outbox` 행

| 필드 | 뜻 |
|---|---|
| `id` | ULID |
| `tenant` | 행의 테넌트(전역 작업이면 null). 워커는 이 테넌트로 `with_tenant` 를 열고 처리기를 부른다 |
| `topic` | 처리기 이름(예: `notify.send`). 등록되지 않은 topic 으로 쓰면 오류 |
| `payload` | JSON |
| `idempotency_key` | (`topic`, `idempotency_key`) 유일 — 같은 키로 또 쓰면 앞 행을 돌려준다 |
| `due_at` | 이 시각 전에는 집지 않는다 |
| `attempts` / `max_attempts` | 집힐 때마다 1 늘어난다 / 기본 8. 8 보다 크게 `enqueue` 해도 같다 — 총 시도 수이고 간격표는 모자라면 처음부터 다시 돈다(재큐와 같은 규칙) |
| `locked_until` | 임대 끝(집을 때 `now + 5분`) |
| `lookup_first` | 앞 시도의 결과를 아직 모른다 — 다음 시도는 `lookup` 부터(재집기 뒤 조회가 일시 실패한 행) |
| `status` | `pending`·`sending`·`done`·`dead`·`unknown` |
| `last_error`, `created_at`, `finished_at` | |

- 행은 업무 변경과 **같은 트랜잭션**에서 쓴다(`outbox.enqueue`). 롤백되면 행도 없다. 보내는 일은 커밋 뒤 워커만 한다 — 요청 프로세스가 커밋 직후 죽어도 행이 남아 다음 워커가 보낸다.
- 재시도: n 번째 실패 뒤 `[1, 5, 15, 60, 180, 360, 720]` 분의 n 번째 간격 뒤(`due_at`)에 다시. 8번째 실패(`attempts = max_attempts`)에 `dead`. 벡터 [`vectors/core/outbox-retry.json`](../vectors/core/outbox-retry.json).

### 처리기

topic 마다 하나(`core.outbox.handlers` — 같은 topic 에 다른 클래스면 `RegistryConflict`). `send(row)` · `lookup(row)` · `failed(row, error)`.

처리기는 오류를 갈래로 올리고, 워커가 `core.errors.worker_outcome(exc, phase="send")` 로 행 결과를 정한다.

| `send` 결과 | 행 | `failed` 콜백 | 곁가지 |
|---|---|---|---|
| 정상 반환 | `done` | — | — |
| `Transient`(일시 오류) | `pending`, `due_at` 을 재시도 간격만큼 뒤로. 횟수가 다 찼으면 `dead` | 다 찼을 때만 | 다 차면 운영 알림 |
| 그 밖의 예외(처리기 버그 등) | `Transient` 와 같다(`last_error` 에 예외 이름). 그 행만 — 같은 바퀴의 다른 행은 그대로 처리한다 | 다 찼을 때만 | 다 차면 운영 알림 |
| `Rejected`·`NotFound`·`Conflict`·`NotPermitted`(다시 해도 같은 결과) | 곧바로 `dead` | 1 | `NotPermitted` 면 보안 기록 `worker.denied`(`meta.source` = `outbox:<topic>`) |
| `NeedsHuman`(보냈는지 모름)·재조회 `Seen.UNKNOWN`(앞 시도 결과를 못 알아냄) | `unknown` — 다시 보내지 않는다 | 1 | 운영 알림(`kit_ops_alert` boundary `worker outbox:<topic>`) |
| 설정 오류(`KitConfigError`·`ImproperlyConfigured`) | 곧바로 `dead` | 1 | 운영 로그·알림 |

- `last_error`·콜백 글: `Transient`·`Rejected`·`NeedsHuman` 클래스 자체는 메시지만, 그 밖은 `클래스: 메시지`.
- `failed` 콜백이 예외를 내면 행 상태는 위 표대로 두고 예외를 운영 로그에 남긴다(재시도하지 않는다).

- 결과는 **지금 임대 주인일 때만** 쓴다(`status=sending AND attempts=<집을 때 값> AND locked_until >= now` 조건부 갱신, `now` 는 쓰는 순간 다시 얻는다). 임대가 끝났으면 — 다른 워커가 다시 집었든 아니든 — 늦게 끝난 워커는 아무것도 바꾸지 않고 `failed` 도 부르지 않는다. 그 행은 만료 회수가 `lookup` 으로 결과를 정한다. 정각(`locked_until = now`)은 아직 주인 몫이다(다시 집기는 `locked_until < now`).

- 임대가 끝난 `sending` 행 = 앞 워커가 보내다 죽었다. 다시 집은 워커는 보내기 **전에** `lookup` 을 부른다: `done`(이미 닿음 → 보내지 않고 `done`) · `not_found`(다시 보낸다) · `unknown`(재조회할 수 없는 처리기 → 보내지 않고 `unknown`, 사람 확인 대기). `lookup` 이 예외(일시 조회 실패)를 내면 `lookup_first` 를 켠 채 재시도 대기(`pending`)로 돌린다 — 다음 집기도 보내기 전에 `lookup` 부터 한다(E1 #80). 재조회가 `not_found` 로 끝난 뒤의 보내기 실패는 표지를 지운다.
- `lookup_first` 는 행이 `sending` 을 떠나는 모든 길에서 쓴다: 결과(보냈는지)를 모른 채 떠나면 켠다 — 종료 신호로 놓아준 행(「종료 신호」), 재조회 예외의 재시도·`dead`(마지막 시도), 다시 집힌 행이 재조회 전에 처리기 밖 예외(`renew`·문맥·처리기 찾기)를 낸 재시도·`dead`, `send` 를 부른 뒤 끝 쓰기 전에 난 예외, 다시 집힌 행의 처리기 없음 `dead`. 결과를 알면 끈다 — `send` 예외(보내지 않음)의 재시도·`dead`, `done`, `unknown`(사람이 확인한 뒤 재큐하면 보낸다). 재큐(`requeue`)는 표지를 그대로 둔다 — `dead` 로 끝난 행을 다시 돌려도 `lookup` 부터 한다. 시험 `test_core_outbox_lookup_first.py`, 벡터 `compat/errors/worker.json#outbox_e1_*`.
- `dead`·`unknown` 으로 끝나면 `failed` 를 불러 업무 쪽 상태를 맞춘다.
- 외부에 `idempotency_key` 를 같이 보낼 수 있으면 보낸다. 받는 쪽 처리기도 이 키로 중복을 버린다.

### 전이표 `outbox.OUTBOX`

| 상태(분류) | `pending`(open)·`sending`(leased)·`done`(done)·`dead`(failed)·`unknown`(needs_human) |
|---|---|
| 생성 | `pending` 만(`enqueue` 가 `check_initial`) |

| 간선 | 출발 → 도착 | 쓰는 자리 · guard |
|---|---|---|
| `pick` | `pending`(`due_at <= NOW`)·`sending`(`locked_until < NOW`) → `sending` | `worker.claim` — 잠금 조회로 읽은 상태·`attempts`. `attempts+1`·`locked_until` 을 함께 쓴다 |
| `finish`·`retry`·`give_up`·`uncertain` | `sending` → `done`·`pending`·`dead`·`unknown` | `worker._finish`·`_retry` — 주인 표지 `attempts=<집을 때>` |
| `release` | `sending` → `pending` | `worker.release`(종료 신호, 「종료 신호」) — 주인 표지 `status=sending AND attempts=<집을 때>`(마감은 보지 않는다). 임대를 비운다 |
| `cancel` | `pending` → `done` | 예약 호출 취소(`jobs.calls.cancel`)·메시지 취소(`notify.cancel`) — 잠금 아래 |
| `requeue`(수동) | `dead`·`unknown` → `pending` | `outbox.requeue` 만 |

벡터 [`vectors/core/outbox/transitions.json`](../vectors/core/outbox/transitions.json)(`as_table()`).

### 재큐 `outbox.requeue(row_id, *, actor)`·`manage.py kit_outbox requeue <id>`

- `dead`·`unknown` 행을 `pending` 으로 — `due_at=now`, `locked_until`·`finished_at` 비움, `lookup_first` 는 그대로(결과를 모르는 행은 다음 집기가 `lookup` 부터). 재큐의 한 길이다(`kit_outbox requeue`·`kit_events requeue` 가 이것만 부른다).
- `attempts` 는 **되돌리지 않는다** — 주인 표지라서 되돌리면 늦은 옛 워커의 마감이 다시 맞는다. 재시도 몫은 `max_attempts = attempts + 8` 로 늘리고, 재시도 간격표는 처음부터 다시 돈다(`(attempts−1) mod 7 + 1` 번째 간격).
- topic 별 적격 훅 `@outbox.requeue_check(topic)` — `fn(row) -> None`, topic 마다 하나(다른 함수를 겹쳐 등록하면 `KitConfigError`). 간선을 쓰기 전에 부르고, `Rejected` 를 올리면 행은 그대로다.
- 없는 행 `NotFound`, 다른 상태 `IllegalTransition`(409). 명령은 종료 코드 1. 성공하면 운영 로그 `sandcorp_kit.ops` 에 `actor` 와 함께 남긴다.

### 당기기 `outbox.hasten(*, topic, key_prefix=None, ids=None, tenant=<문맥>) -> int`

대기 행의 다음 시도 시각을 지금으로 당긴다(예: 앱이 메일함을 다시 연결한 뒤 그 연결의 대기 답장을 곧바로 보낸다). 당긴 행 수를 돌려준다. 간선이 아니다 — 상태는 그대로 `pending` 이고 `due_at` 만 바뀐다. **한 번의 조건부 UPDATE** 다(읽고 나서 쓰지 않는다).

| 조건 | 값 |
|---|---|
| `topic` | 같다. 빈 글이면 `InvalidArgs` |
| `status` | `pending` — `sending`(임대 중)·`dead`·`unknown`·`done` 은 그대로 |
| `locked_until` | 없음(null) |
| `due_at` | `> now` — 이미 지금 이전인 행은 늦추지 않고 세지도 않는다 |
| `tenant` | `enqueue` 와 같다 — 지금 문맥의 테넌트(문맥이 없으면 전역 행), `tenant=` 를 주면 그것. 다른 테넌트·전역 행은 그대로 |
| `key_prefix` | `idempotency_key` 가 이 글로 시작한다(글 그대로 — `%`·`_` 는 무늬가 아니다). 빈 글이면 `InvalidArgs` |
| `ids` | 행 id 가 이 안에 있다. 빈 묶음이면 0(질의 없음) |

- `key_prefix` 와 `ids` 중 **하나는 있어야 한다.** 둘 다 없으면(`topic` 만이면) `InvalidArgs` 로 거부한다 — 실수로 topic 전체를 당기지 않게. 둘 다 주면 둘 다 맞는 행만.
- 쓰는 열은 `due_at`(= 지금) 하나뿐이다. `attempts`·`max_attempts`·`lookup_first`·`last_error`·재시도 표는 그대로다.
- 경합: 임대 중인 행은 조건에서 빠지고, 당겨진 행은 이어서 `pick` 의 조건부 갱신(`attempts` 표지)으로만 집힌다. 당기는 사이 워커가 집어도 두 번 시도되지 않는다. 시험 `test_core_outbox_hasten.py`(조건·거부·테넌트·UPDATE 한 문장), `test_lease_race.py::test_outbox_hasten_*`(PostgreSQL·MySQL).
- 시험 안에서 시각을 당길 때도 `Outbox.due_at` 을 직접 고치지 않고 이 함수를 쓴다.

### 워커 `manage.py kit_worker`

- 한 바퀴: `status=pending AND due_at <= now` 또는 `status=sending AND locked_until < now` 인 행을 `due_at, id` 순으로 최대 20개 `SELECT … FOR UPDATE SKIP LOCKED` 로 집어 `sending`·임대·`attempts+1` 로 커밋한 뒤 하나씩 처리한다. 워커 둘이 같은 행을 집지 않는다.
- 행 차례마다: 아직 차례가 오지 않은 묶음 행의 임대를 `now + 5분` 으로 이어 주고(주인 조건이 맞는 행만), 이 행의 임대를 다시 확인·연장한 뒤 처리한다. 확인이 실패하면(임대가 끝났거나 남이 집음) 그 행은 건너뛴다. 앞 행이 오래 걸려도(예: 보내기 30초 × 20건) 뒤쪽 행이 남에게 다시 집히지 않고, 한 행의 보내기가 임대를 넘기면 그 뒤 행은 만료 회수 몫이 된다(E2 #81).
- 박동: `WorkerHeartbeat(worker_id, at)` 를 30초마다 쓴다. `worker_id` 기본은 `<호스트>:<pid>`.
- `--once` 는 한 바퀴만(시험·크론) — 신호 처리기를 걸지 않는다(출력·동작 그대로). 빈 바퀴 뒤 `--interval` 초(기본 2) 쉰다. `--stop-after` 는 「종료 신호」.
- 다른 모듈의 일거리는 `worker.add_step(step, *, release=None)` 으로 같은 바퀴에 붙는다(Outbox 뒤). `kit_jobs` 가 깔리면 예약 작업 실행이 붙는다(spec/modules/jobs.md). `release` 는 선택 — 「종료 신호」.

### 종료 신호 `core.shutdown`

`kit_worker`(`--once` 아님)는 SIGTERM·SIGINT 를 받으면 ① 새 일을 집지 않고 ② 도는 일은 시간 안에 끝나면 끝내고 못 끝내면 끊어 ③ 집어 둔 행을 놓아주고 ④ 종료 코드 0 으로 끝난다. 쉬는 중이면 바로 끝난다. 컨테이너에서는 `kit_worker` 가 PID 1 이라 처리기를 걸지 않은 SIGTERM 은 무시돼 `docker stop` 이 10초 뒤 SIGKILL(종료 코드 137)을 보냈다 — 처리기를 거는 것이 이 절의 일이다. 두 번째 신호는 더 기다리지 않고 바로 끊는다.

**10초 몫.** 10초는 신호를 받은 때부터 프로세스가 사라질 때까지다(`docker stop` 기본, compose `stop_grace_period` 기본).

| 신호 뒤 | 몫 | 하는 일 · 까닭 |
|---|---|---|
| 0 → `STOP_AFTER` = **7초**(`--stop-after`) | 일이 끝나길 기다린다 | 일 하나는 보통 몇 초(앱 A: 평균 3.9~5.9초, 최대 12.1초, 한도 120초 — 밖으로 나가는 HTTP 를 기다린다)라 7초면 대부분 끝나고, 끊기는 것은 긴 꼬리뿐이다. 더 늘리면 아래 몫이 모자라 DB 가 느릴 때 SIGKILL 이 먼저 온다. 더 줄이면 끝낼 수 있던 일을 끊어 「결과 모름」이 는다 |
| 7 → 8초 (`GRACE` = **1초**) | 알림·콜백 상한 | 이미 기록한 결과의 알림·`failed` 콜백·사건 내기·커밋 뒤 콜백은 여기까지만 돌고 8초에 강제로 끊긴다. 앱 코드(웹훅 HTTP 등)가 시간 한도 없이 도는 구간이라 따로 상한을 둔다 |
| 8 → 9초 (`RELEASE` = **1초**) | 놓아주기 상한 | 질의 도중에 끊긴 DB 연결을 닫고 새로 열기, 놓아주기 UPDATE. 9초를 넘기면 놓아주기를 **포기**하고(`shutdown.Abandoned`) 끝낸다 — 남은 행은 임대가 끝날 때 다음 워커가 집는다 |
| 9 → 10초 (`EXIT_ROOM` = **1초**) | 인터프리터 종료 | 연결 닫기·종료 처리. 넘으면 SIGKILL |

`STOP_AFTER + RESERVE = BUDGET = 10`, `RESERVE = GRACE + RELEASE + EXIT_ROOM = 3`. 운영에서 compose `stop_grace_period` 를 **10초보다 줄이지 않는다**(기본 10초 그대로 두거나 늘린다 — 늘렸으면 `--stop-after` 도 그만큼 늘려 몫을 맞춘다).

**끊기.** 신호를 받은 때 알람(`SIGALRM`, `ITIMER_REAL`)을 걸어 `STOP_AFTER`·`+GRACE`·`+RELEASE` 에 차례로 울린다. 7초에 주 스레드의 도는 일에 `shutdown.Interrupted` 를 **한 번** 올린다 — 막힌 소켓 읽기·`sleep` 도 풀린다. `Interrupted` 는 `BaseException` 이라 처리기 코드의 `except Exception` 이 삼켜 실패로 적을 수 없다(워커 자신의 `except Exception`·`send_robust` 도 지나간다). 알람이 없는 판(Windows)과 **주 스레드가 아닌 곳**(`kit_worker` 를 스레드에서 돌릴 때)은 처리기·알람을 걸지 않고 전처럼 돈다(경고 로그 한 줄, 신호로 멈추지 않는다).

신호 처리기는 **잠금을 잡지 않는다** — 플래그 하나만 쓴다(`threading.Event.set()` 은 주 스레드가 그 잠금을 쥔 순간 신호가 오면 교착한다). 쉬는 중(`wait`)은 0.05초마다 플래그를 보므로 신호 뒤 0.05초 안에 깬다.

**결과 기록은 끊지 않고, 그 뒤의 앱 코드는 상한까지만 돈다.** 구간을 둘로 나눈다.

- `shutdown.shield()` — **DB 상태 쓰기만** 감싼다(집기 `claim`·끝 쓰기·재시도 쓰기·꺼낸 행을 `current` 에 넣기). 안에서 알람이 울리면 끊지 않고 미뤄 두었다가(`pending`) 나온 뒤 **앱 코드 직전의 `shutdown.checkpoint()`**(`handler.lookup`·`handler.send`·작업 본문·일거리 `step`)에서 올린다. 그래서 끝난 일이 도로 `sending`·`running` 이 되어 다시 돌지 않고, 끊김은 아직 시작하지 않은 일을 놓는 쪽으로 간다.
- `shutdown.notify(what, fn)`·`shutdown.committing(what)` — 결과를 **기록한 뒤**의 알림·콜백(`worker_report`·`worker_gave_up`·`worker_needs_human`→`kit_ops_alert` 수신자, 처리기 `failed`, `jobs.run.failed` 사건 내기, `on_commit` 콜백). 7초가 지나도 `GRACE` 까지는 더 돌고 8초에 강제로 끊긴다. 결과 쓰기와 그 커밋은 `committing` 의 `shield` 가 지킨다 — 커밋 전의 끊김은 그대로 올라가 쓰기가 되돌아가고, 커밋 뒤의 `on_commit` 은 알림 구간으로 돈다. `failed` 콜백·사건 내기는 같은 트랜잭션 안의 세이브포인트에서 불러, 끊기면 그 콜백·사건만 되돌아가고 끝 상태는 그대로 커밋된다.

**끊긴 알림은 조용히 사라지지 않는다.** `what` 을 `sandcorp_kit.worker` 로그(WARNING)에 남긴다 — 「종료 상한에 끊겨 끝내지 못했다: Outbox <pk>(<topic>) 사람 확인 알림」처럼 어느 행의 무슨 알림인지만, 본문·비밀값은 없다. 이미 상한이 지난 뒤면 부르지도 않고 「종료 중이라 부르지 못했다: …」를 남긴다. 알림·콜백이 끊겨도 **기록된 결과는 그대로**다: 행을 놓지도, 다시 돌리지도 않는다(끝 상태가 이미 커밋돼 주인 표지가 맞지 않는다).

**파이썬이 끊을 수 없는 것.** DB 드라이버의 C 호출 안(느린 쿼리·연결 맺기)이나 `BaseException` 을 삼키고 계속 막히는 앱 코드는 알람이 처리기를 부르지 못해 끊기지 않는다. 이때는 9초의 포기(`Abandoned`)도 그 호출이 돌아온 뒤에야 오고, 그전에 10초가 되면 SIGKILL 이다 — 놓지 못한 행은 임대 만료가 푼다(정합성은 잃지 않는다: 위 입구 표의 「결과 모름」 규칙이 받는다). 이 한계는 워치독 스레드·`os._exit` 로 메우지 않는다.

**놓아주기.** 끊기거나 멈출 때 집어 둔 행은 **내가 아직 임대한 행만** 바꾸는 한 번의 조건부 UPDATE 로 놓는다 — 그 사이 남이 집었거나(`attempts` 증가) 끝난 행은 건드리지 않는다. 끊긴 뒤에는 DB 연결부터 닫고 새 연결로 쓴다(질의 도중에 끊겼을 수 있다). 새 연결과 UPDATE 도 `RELEASE` 상한 안이다 — 넘으면 놓기를 포기하고(`Abandoned`, `kit_worker` 가 잡아 종료 코드 0) 임대 만료에 맡긴다. 꺼낸 행은 `left` 에서 빠지는 순간 `current` 에 든다(그 사이는 `shield`) — 임대를 이어 주는 `lease.keep` 에서 끊겨도 행을 잃지 않는다.

| 입구 | 집는 자리 | 시작 전 놓아주기 | 도는 중 끊기 | 결과 모름 | 끝난 뒤 알림 끊김 |
|---|---|---|---|---|---|
| Outbox | `worker.claim` — 한 바퀴 최대 20 | `worker.release(sent=False)`: `release` 간선, `pending`·임대 비움·`attempts-1`. 다시 집힌 행(앞 시도 결과 모름)은 `lookup_first` 를 켠다. 바로 집힌다 | `handler.send`·`lookup` 에서 끊기면 `release(sent=True)`: `pending`·`attempts` 그대로(그 시도는 셈에 든다)·`lookup_first` 켬. `send` 를 부르기 전이면 시작 전과 같다 | 다음 집기가 `lookup` 부터 — `done`(보내지 않음)·`not_found`(다시 보냄)·`unknown`. 놓아준 탓에 두 번 나가지 않는다 | `worker_report`·`worker_gave_up`·`worker_needs_human` 수신자와 처리기 `failed` 가 `GRACE` 에 끊겨도 끝 상태(`done`·`dead`·`unknown`·재시도)는 커밋된 그대로 — 행을 놓지도 다시 돌리지도 않고 빠진 알림을 로그에 남긴다 |
| JobRun | `runner.claim` — 최대 20 | `runner.release(started=False)`: `pending` 출신은 `release` 간선(`pending`·임대 비움·`attempts-1`·첫 집기면 `started_at` 비움), 다시 집힌 `running` 출신은 `lapse`(집기 전 모습 그대로) | 본문(·하위 만들기)에 들어간 뒤 끊기면 `lapse`: `running` 그대로·임대만 끝남·`attempts` 그대로 | 임대 만료와 같다(spec/modules/jobs.md): 다음 워커가 바로 집어 본문을 다시 돈다(멱등 의무). `attempts > retries+1` 이면 돌지 않고 `timeout` — `retries=0` 인 작업이 끊기면 다음 집기에 `timeout` 이 된다 | `worker_report` 수신자와 `jobs.run.failed` 사건이 `GRACE` 에 끊겨도 끝 상태는 그대로 — 회차를 놓지도 다시 돌리지도 않고 빠진 알림·사건을 로그에 남긴다 |
| `add_step` 일거리 | 일거리가 정한다 | 종료가 요청되면 일거리를 더 부르지 않는다. 도는 일거리는 `shutdown.requested()` 를 보고 스스로 멈춘다 | `step` 에서 `Interrupted` 가 나오면 `release(worker_id)` 훅(`add_step(step, release=…)`)을 부른다 — 훅이 없으면 임대가 끝나는 때 다음 워커가 집는다 | 일거리의 규칙 | 일거리의 규칙. `release` 훅은 `RELEASE` 상한 안(넘으면 포기) |

`add_step` 의 `release` 훅도 같은 규칙이다 — 앱 코드이므로 `RELEASE` 상한 안에서 돈다(넘으면 포기). 앱이 이미 등록한 `add_step(step)` 함수와 처리기는 고치지 않아도 그대로 돈다 — 종료가 요청되면 더 불리지 않고, 도는 중이면 시간이 되어 끊긴다. `kit_worker --once`·`worker.run_once()` 의 출력과 동작은 그대로다(종료 요청이 없으면 아무것도 바뀌지 않는다).

`attempts-1` 은 시작하지 않은 행만이다 — 주인 표지를 되돌려도 안전하다: 그 행을 도는 누구도 없고(이 워커가 놓았다), 다른 워커의 늦은 쓰기는 표지(`attempts`)가 앞서 있거나 `pending` 이라 맞지 않는다. 시험 `test_core_worker_stop.py`(입구별 놓아주기·끊기·쓰기와의 겹침·알림 구간·잠금 없는 처리기·주 스레드 밖), `test_core_worker_stop_process.py`(실제 SIGTERM — 쉬는 중·짧은 일·끝나지 않는 일 Outbox·예약 작업·끝나지 않는 알림 수신자·끊김을 삼키는 수신자, 종료 코드 0).

### `/healthz`·`/readyz`

`api.add_router("", health_router())`(`sandcorp_kit.core.http`, extra `ninja`). `GET`·`HEAD`, 인증 없음. 판정 `core.health.readiness` 는 ninja 없이 적재된다(`kit_watchdog`·시스템 점검이 같이 쓴다).

| 경로 | 200 | 503 |
|---|---|---|
| `GET /healthz` | 프로세스가 요청을 받는다(바깥 상태를 보지 않음) | — |
| `GET /readyz` | `{"status": "ok", "checks": {"db": "ok", "outbox": "ok", "worker": "ok", "ops": "ok"}}`(설치한 모듈이 항목을 더한다 — `privacy`) | DB 실패(`db: down`), `OUTBOX_MAX_LAG` 보다 오래 밀린 `pending` 행(`outbox: backlog:<건수>`), 90초 안 박동 없음(`worker: stale`), 적용 안 된 `kit_core` 마이그레이션·운영 설정 전역 행 없음(`ops: not_migrated`) 중 하나라도. 본문 `status` 는 `unavailable` |

워커 박동 감시는 워커 밖에서 한다(납품 운영 템플릿).

## 구독 `core.events`

사건 하나를 구독 그룹마다 정확히 한 번 처리한다. 발행은 업무 트랜잭션 안의 Outbox 행(topic `core.event`), 배달은 워커다.

### 발행 `emit(name, *, payload, aggregate=None, tenant=<문맥>, actor=None, source="kit", event_id=None, occurred_at=None, stable_occurred_at=False, signal=None, sender=None)`

- 이름은 `spec/events.md` 의 카탈로그(`KIT_EVENTS` 11개) 또는 `declare_event(name)` 로 더한 것. 없는 이름·형식 틀린 이름은 설정 오류.
- 동기 신호(`signal`)를 먼저 보내고(인자 그대로), 구독 그룹마다 Outbox `core.event` 행 하나. 행의 `tenant` 는 사건의 테넌트, `idempotency_key` 는 `event_key`.
- 봉투 `EventEnvelope`: `event_id`·`source`·`name`·`tenant_id`·`aggregate`·`occurred_at`·`received_at`·`deadline_basis`·`schema_version`·`payload`·`actor`.

### 구독자 `@subscriber(name, *, group)`

- 앱의 `subscribers.py` 에 둔다(`kit_core` 가 앱 적재 때 모은다). `(name, group)` 겹침·없는 이름·틀린 그룹 형식은 설정 오류.
- 구독자 효과는 **DB 쓰기와 `follow_up(topic, payload, *, name)` 뿐**이다. `follow_up` 행의 `idempotency_key` 는 `<group>:<event_key>:<name>` 로 고정 — 재배달해도 같은 행이다.

### 처리 표 `ProcessedEvent`

| 열 | 내용 |
|---|---|
| `event_key` | 유일. `sha256(tenant|source|name|group|event_id)` — 칸에 `%`·`|` 가 있을 때만 퍼센트 인코딩, 전역은 `-`. 벡터 `vectors/core/event-key.json` |
| `tenant`·`source`·`name`·`group`(열 `subscriber_group`)·`event_id`·`processed_at` | 기록 |

배달: 세이브포인트 안에서 처리 표 행을 넣고, 그 유일 제약 위반만 「이미 처리됨」(구독자 0번)으로 본다. 다른 무결성 오류는 그대로 올린다. 구독자 예외 → 처리 표 행도 롤백(재시도에서 1번). 임대가 끝난 행의 `lookup` 은 처리 표를 본다.

### 수신 기한

`EVENTS.REPLAY_DAYS`(기본 400일). 기준은 키트 사건·`stable_occurred_at=True` 출처는 `occurred_at`, 그 밖은 봉투의 `received_at`(재시도·재큐가 바꾸지 않는다). 밖이면 배달은 `EventTooOld`(400 `event_too_old`, 행 `dead`), `kit_outbox requeue` 는 `requeue_check("core.event")` 훅이 거부하고 상태를 바꾸지 않는다.

### 효과 입구 가드

배달 중에는 문맥 표지(`core.effects.delivering`)가 서고, 효과 입구가 `guard_effect` 로 표지를 보면 설정 오류 `SubscriberSideEffect`(→ 행 `dead` + 운영 알림, 처리 표 행 롤백). 표지 밖에서는 아무것도 하지 않는다.

| 효과 입구 | 막는 자리 |
|---|---|
| 바깥 HTTP | 전송기 `Transmitter.fetch`(관문 `core.outbound`) |
| 알림 채널 | `notify.channels.channel_for()`, 키트 채널의 `send`(`FakeChannel`·`SmtpChannel`·`SolapiChannel`)·`status`(솔라피) |
| AI 제공자 | `ai.providers.provider()`, 키트 제공자의 `complete` |
| 메일 | `core.mail.GuardedBackend.send_messages` — Django `send_mail`·`EmailMessage.send` 가 모두 지난다 |

메일: 기본 메일 연결을 `sandcorp_kit.core.mail.GuardedBackend` 로 두고(5.2–6.0 `EMAIL_BACKEND`, 6.1 `MAILERS["default"]["BACKEND"]`), 원래 백엔드는 `SANDCORP_KIT["EMAIL_BACKEND"]`(기본 SMTP). 생성 인자는 원래 백엔드로 그대로 간다. 점검 `kit_core.E141`. 허용 메일 연결은 이 기본 연결 하나다.

정적 검사(보조):

| 검사 | 잡는 것 |
|---|---|
| ruff banned-api | `smtplib.SMTP`·`SMTP_SSL`·`LMTP`(예외 클래스는 허용) |
| `tools/check_effects.py` F001 | `get_connection(backend=…)`·`get_connection("…")` |
| `tools/check_effects.py` F002 | `subscribers.py` 의 효과 모듈 import — `core.outbound`·`core.mail`·`notify.channels`·`notify.solapi`·`ai.providers`·`django.core.mail`·`smtplib`·바깥 HTTP·소켓 |

예외 줄은 끝에 `# check_effects: allow — <까닭>`.

### 입구

| 입구 | 성공 | 거부 |
|---|---|---|
| 첫 배달 | `test_core_events.py::test_first_delivery_calls_subscriber_once_and_records` | `test_core_events.py::test_subscriber_exception_rolls_back_record_and_retry_calls_once` |
| 임대 만료 재배달 | `test_core_events.py::test_lease_expired_redelivery_does_not_call_again`(처리 표 → 0번) | 위와 같음 |
| 같은 바깥 사건 다시 | `test_core_events.py::test_same_external_event_again_is_zero_and_other_tenant_or_source_is_each_once` | `test_core_events.py::test_same_external_event_in_a_new_outbox_row_is_zero` |
| 키 직렬화·NULL·동시 INSERT | `vectors/core/event-key.json`, `test_core_events.py::test_event_key_fields_do_not_collide` | `test_core_events.py::test_concurrent_delivery_of_same_key_records_one`(PostgreSQL·MySQL, SQLite 는 한 연결 순차) |
| 수신 기한 | `test_core_events.py::test_kit_event_deadline_uses_occurred_at_with_400_day_boundary` | `test_core_events.py::test_external_without_stable_occurred_at_uses_received_at` |
| `kit_outbox requeue` | `test_core_events.py::test_requeued_processed_event_calls_zero[kit_outbox]` | `test_core_events.py::test_kit_outbox_requeue_of_too_old_event_is_refused_and_unchanged[kit_outbox]` |
| `kit_events requeue`·`dead` | `test_core_events.py::test_requeued_processed_event_calls_zero[kit_events]`(처리된 사건 → 0번), `test_kit_events_dead_lists_dead_event_rows_only` | `test_core_events.py::test_kit_outbox_requeue_of_too_old_event_is_refused_and_unchanged[kit_events]`(수신 기한 밖), `test_kit_events_requeue_refuses_non_event_row_and_missing_id` |
| 동기 신호 → `emit`(11개) | 각 모듈 `test_compat_vector_*`(신호·봉투 벡터), `test_ai_run.py::test_run_completed_signal_inside_settle_then_subscriber_row` | `test_ai_run.py::test_run_completed_rollback_drops_receiver_writes_and_rows`(롤백 → 수신자 쓰기·구독 행 0) |
| 구독자 예외·롤백 | `test_core_events.py::test_subscriber_exception_rolls_back_record_and_retry_calls_once`(재시도에서 1번) | 위와 같음(처리 표 행 없음) |
| 직접 효과 | `test_core_effects.py::test_same_helper_outside_delivery_passes`(배달 밖 같은 도우미 통과)·`test_follow_up_is_allowed_in_subscriber` | `test_core_effects.py::test_effect_through_helper_in_subscriber_is_refused`(`send_mail`·`EmailMessage.send`·전송기·`channel_for`·`provider`)·`test_held_channel_and_provider_are_refused_too`, 감싸지 않은 메일 → `test_unwrapped_mail_backend_is_e141`, `subscribers.py` import → `test_effect_path_is_reported` |
| 다른 무결성 오류 | 해당 없음(거부만) | `test_core_events.py::test_other_integrity_error_in_subscriber_is_not_swallowed` |
| 마이그레이션 `0004_processed_events` | `test_core_events.py::test_processed_events_migration_rollback_then_forward` | 위와 같음(되돌림) |
| 데모(종단) | 명단 확정(HTTP) → 봉투 → 구독 배달 → 후속 처리기 메일 한 통: `example/tests/test_student_import.py::test_committed_import_reaches_summary_mail_through_subscriber`. 구독자 단위: `example/tests/test_subscribers_demo.py::test_import_committed_queues_summary_mail_outside_delivery` | `example/tests/test_subscribers_demo.py::test_subscriber_sending_mail_directly_is_dead_without_mail` |

## 상태 전이표

`core.transitions.StateMachine` — 한 모델의 상태 열 하나에 대한 전이 선언. 대상은 ImportJob·JobRun·AiRun·Outbox 넷뿐이다(`Message` 등은 보존 계약 벡터로만 고정).

| 선언 | 뜻 |
|---|---|
| `kinds` | 상태마다 분류 하나 — `open`·`leased`·`done`·`failed`·`needs_human`. 열거형(choices)과 같은 집합 |
| `initial` | 새 행이 가질 수 있는 상태(`check_initial`) |
| `imported` | 앱 이전 가져오기만 새 행으로 쓸 수 있는 상태 — 기본 빈 집합. `check_initial(state, obj, imported=True)` 만 `initial` 에 더해 허용한다. `as_table()`·벡터에는 싣지 않는다 |
| `edges` | 이름 → `Edge(from_, to, where=, manual=)`. 도착 상태는 하나. `from_=ANY` 는 상태 조건 없음 |
| `where` | 상태 밖 적격 조건(지금 코드의 식 그대로). 시각은 `NOW`(전이 때 시계 값) |
| `manual` | 관리 명령만 쓰는 간선. 끝 상태(`done`·`failed`·`needs_human`)에서 나가는 간선은 이것뿐 |

- `transition(qs, pk, edge, *, guard=None, **fields)` → 바뀐 행 수. `UPDATE … SET <field>=to, **fields WHERE pk [AND <field> IN from_] AND where AND guard`. 테넌트 모델은 `scoped_update`. `RETURNING` 을 쓰지 않는다. `fields` 에 상태 칸이 오면 `KitConfigError`(도착 상태는 간선이 정한다 — `mirror` 도 같다).
- `transition_or_raise` — 0행이면 다시 읽어 `NotFound`(행 없음) 또는 `IllegalTransition`(409 `illegal_transition`, extra `current`·`edge`). 모델별 `error=` 로 바꿀 수 있다.
- `can`·`check` — DB 없는 판단. 없는 간선 이름은 `KitConfigError`.
- 임대(열·주인 표지·길이·회수 식)는 부르는 헬퍼가 소유하고 `guard`·`fields` 로 넘긴다. 이벤트·신호·감사는 부른 서비스 함수가 낸다.
- 임대의 공용 식은 `core/lease.py` 한 곳이다: `held`(주인 조건 — 표지 AND 마감 `>= now`)·`expired`(다시 잡기 조건 — 마감 `< now`, `held` 의 여집합)·`renew`·`keep`·`take_over`(마감이 지난 처리중 행을 다시 잡고 `attempts` 하나 올림). 마감 열 이름은 모델마다 다르다(`locked_until`, AI 걸림·제안은 `lease_until`) — `field` 인자로 받고 열 이름을 통일하는 마이그레이션은 두지 않는다(롤링 배포 중 옛·새 워커가 다른 열을 쓰게 되므로).
- `as_table()` — 내보내기 모양. 벡터 `core/transitions/kit-testapp-ticket.json`.
- 같은 (모델, 필드)에 같은 표를 다시 선언하면 갱신(멱등), 다른 표면 `RegistryConflict`(겹침 = 설정 오류; `core.transitions.machines` Registry — identity 는 키와 표 내용). 틀린 전이표는 선언 때 `KitConfigError`. 시작 검사 `kit_core.E111` 은 등록부 밖 경로의 안전망으로 남는다 — 분류 ≠ 열거형, 모르는 분류·상태, 끝 상태에서 나가는 수동 아닌 간선.
- 경합 결과(같은 행을 두 워커가 집으면 하나만 1행)는 PostgreSQL·MySQL 에서만 약속한다.
- `mirror(obj, edge, **fields)` — 이미 쓴 전이를 메모리의 행에 옮긴다(DB 쓰기 없음). 같은 행을 이어 쓰는 헬퍼가 새 `attempts` 를 주인 표지로 쓰게 한다.
- 선언: Outbox `core.outbox.OUTBOX`(위 「Outbox·워커」), JobRun `jobs.runner.RUNS`(spec/modules/jobs.md), ImportJob `sheets.importing.IMPORT`(spec/modules/sheets.md), AiRun `ai.budget.AI_RUNS`(spec/modules/ai.md).
- `check_initial(state, obj=None)` — `obj` 를 주면 저장 전 행의 상태 칸을 그 상태로 채운다(받은 새 인스턴스를 `save(force_insert=True)` 하는 `ai.budget.reserve`).
- `check_initial(state, obj=None, *, imported=False)` — `imported=True` 면 `initial` 에 선언한 `imported` 상태도 허용한다(문의함 `import_record` 의 처리됨·닫힘 행. 전이표를 우회하는 한 곳이라 호출한 쪽이 시각·상태 결속을 검사한다). 선언의 모르는 `imported` 상태는 `problems()` 의 `imported 의 모르는 상태 …`.
- 아직 옮기지 않은 대상 `core.transitions.UNMOVED` 는 비었다(넷 모두 옮김).

### 입구

| 입구 | 성공 | 거부 |
|---|---|---|
| 선언·내보내기 `as_table` | `test_core_transitions.py::test_registered_and_table_matches_vector`, 대상마다 `test_core_transitions_outbox_jobrun.py::test_table_matches_vector`·`test_core_transitions_import_ai.py::test_table_matches_vector` | `test_duplicate_registration_refused`(같은 (모델, 필드) 두 번 → `KitConfigError`) |
| 시작 검사 `kit_core.E111` | `test_e111_clean_with_registered_machines` | `test_problems_and_e111` |
| `can`·`check` | `test_can_and_check` | `test_unknown_edge_is_config_error` |
| `check_initial(..., imported=True)` | `test_check_initial_imported_states_only_for_import` | 같은 시험 — 선언 밖 상태·보통 호출의 `imported` 상태 → `IllegalTransition`, 모르는 `imported` 상태는 `test_unknown_imported_state_is_a_problem` |
| `check_initial(state, obj=None)` | `test_check_initial`, `test_outbox_enqueue_only_initial_state`·`test_jobrun_create_only_initial_states`·`test_import_created_only_validated`·`test_airun_created_only_pending_or_budget_exceeded` | `test_check_initial` 과 위 넷 — initial 밖 상태 → `IllegalTransition`(`edge=create`) |
| `transition` | `test_transition_writes_target_and_fields`·`test_claim_reclaims_only_expired_lease`·`test_now_follows_clock`·`test_any_edge_from_terminal` | `test_transition_wrong_source_changes_nothing`·`test_transition_guard_mismatch_changes_nothing`(0행), `test_state_field_in_fields_is_config_error`(`fields` 에 상태 칸) |
| `transition_or_raise` | `test_transition_or_raise` | 같은 시험(`NotFound`·`IllegalTransition` 409) |
| `mirror` | `test_outbox_worker_results`(워커가 이어 쓰는 행) | `test_state_field_in_fields_is_config_error`(`mirror` 도 상태 칸 거부) |
| 경합(두 연결 같은 행) | `test_concurrent_claim_only_one_wins`·`test_airun_two_connections_settle_once`(PostgreSQL·MySQL) | 같은 시험(하나만 1행) |
| 대상별 전이(Outbox·JobRun·ImportJob·AiRun) | `test_core_transitions_outbox_jobrun.py`·`test_core_transitions_import_ai.py`, 보존 계약 `test_vectors_core_compat_transitions.py` | `test_outbox_result_edges_refuse_other_states`·`test_jobrun_edges_refuse_finished_row`·`test_airun_double_settle_second_is_zero_rows`·`test_airun_settle_to_unknown_state_is_config_error` |
| ImportJob 쓰기 입구 — HTTP 올리기·확정(`sheets/http.py`) | `test_import_commit_edge`, 데모 `example/tests/test_student_import.py::test_preview_then_valid_only_commit`·`test_revalidation_failure_returns_to_validated_and_commits_again` | `test_import_created_only_validated`, `test_vectors_core_compat_import_ai.py::test_import_e3_late_first_commit` |
| ImportJob 관리 명령 | 해당 없음 — `kit_sheets` 에 올리기·확정 관리 명령이 없다(입구는 HTTP 뿐) | 해당 없음 — 같은 까닭 |
| 관리 화면 `kit_core.E121` | `test_admin_with_readonly_state_passes` | `test_admin_with_editable_state_is_e121` |
| 상태 쓰기 검사(아래) | `test_check_transitions.py::test_allowed_write_is_not_reported`·`test_review_allowed_writes`·`test_repo_state_writes_match_moves_list` | `test_state_write_is_reported`·`test_review_bypasses_are_reported`·`test_scope_includes_module_import_and_get_model` |
| 데모 | `example/tests/test_state_writes_demo.py::test_demo_has_no_editable_state_admin` | 해당 없음 — 데모는 상태를 쓰는 화면이 없다 |

### 상태 쓰기 검사 `tools/check_transitions.py`

대상(`StateMachine` 선언 + `UNMOVED` + 운영 설정 `core/ops.py` `GUARDED`)의 **보호 열**(상태 열. 임대 열 `locked_until`·`attempts` 와 그 밖의 칸은 막지 않는다)에 닿을 수 있는 쓰기를 기본 거부한다. 보는 모듈은 대상 모델을 이름으로 import 하는 모듈, import 한 모듈의 속성으로 대상 모델에 닿는 모듈(`from …core import models; models.Outbox…`), `get_model` 을 부르는 모듈(이름이 리터럴이 아니어도), 그 모델의 앱 모듈 전부다.

| 규칙 | 막는 꼴 |
|---|---|
| S000 | 표지 잘못 — 까닭 없음, `not-target` 에 대상·모르는 모델, 마이그레이션 밖 `migration` 표지 |
| S001 | `update`(`**동적`·대상 QuerySet 의 위치 인자·`QuerySet.update(qs, …)` 포함)·`scoped_update`·`scoped_bulk_*`(import 별칭·모듈 속성 `scoped.scoped_update`·지역 대입 포함)·`_update`·`create(<보호 열>=<initial 밖>)`·`get_or_create`/`update_or_create`(`defaults` 키·동적)·`bulk_update`(필드 변수 포함)·`bulk_create` |
| S002 | `obj.<보호 열> = …`·`setattr(obj, <이름>, …)`(이름이 변수면 동적) |
| S003 | `save()` — 보호 열을 뺀 `update_fields` 리터럴만 통과. 없거나 변수면 거부. 대상 모델의 위치 인자 `save(x)`(Django 5.2 는 받는다)·`<Model>.save(obj)` 도 거부. `save(force_insert=True)` 는 그 앞에서 같은 함수가 **그 모델의 전이표**(`NAME = StateMachine(<Model>, …)`)로 **그 객체**에 `check_initial(<상태>, <객체>)`(또는 `obj=`)나 `check_initial(<객체>.<상태 열>)` 을 불렀을 때만 통과(새 행) |
| S004 | `raw()`·`extra()`·`cursor()`·`RawSQL` |
| S005 | 대상 모델을 등록한 `ModelAdmin` 이 보호 열을 `readonly_fields` 에 두지 않음. 열 전부가 보호 열(`*` — 운영 설정)인 모델은 `core.admin.ReadOnlyAdmin` 바탕이 아님(런타임 점검 `kit_core.E121` 과 같은 규칙) |
| S006 | 신뢰된 쓰기 진입점 — `trusted_entry()` 를 `management/commands/`·`migrations/` 밖에서, `migrate_values()` 를 `migrations/` 밖에서 부름(검사하는 파일 전부. `core/ops.py` 와 시험은 뺀다) |

- **receiver 판정**: `<Model>.objects`·`_default_manager`·`_base_manager` 사슬(`.iterator()` 포함), 모듈 속성 `models.<Model>`, 지역 별칭(`qs = Outbox.objects.filter(…)` — 다시 대입되면 마지막 대입, 분기마다 다르면 해석 불가), 반환 주석이 `QuerySet[<Model>]`·`<Model>` 인 함수(같은 모듈 → import 한 이름), `<Model>(…)`·`get/first/last/create/get_or_create`·`get_scoped`·`apps.get_model(…)`, `for x in <QuerySet>`, 인자·지역 타입 주석, 모델 메서드의 `self`·`super()`.
- **통과**: 다른 모델로 해석된 쓰기(같은 앱 `Message`·`AiBudget` 포함), 모델이 아닌 타입 주석의 객체(`record: LogRecord`), 해석 못 해도 보호 열이 리터럴로 안 보이는 쓰기(`.update(reserved=…)`, 보호 열 없는 `update_fields`), 대상 모델로 해석되지 않는 receiver 의 위치 인자 `save(…)`·`update(…)`(통합 문서·사전 등 다른 객체).
- **거부 고치기**: 동작을 바꾸지 않는 타입 주석을 더하거나 그 문장에 `# transitions: not-target <Model> — <까닭>`(검사기가 그 모델이 대상 밖인지 본다).
- **허용 자리**: `core/transitions.py`·`core/ops.py`·`core/scoped.py`(범용 쓰기 도구 — 호출자를 `scoped_*` 규칙으로 본다), `core/db_testing.py`(시험 뒤처리 — 표를 통째로 비운다), 시험. 데이터 마이그레이션은 파일에 `# transitions: migration — <까닭>` 이 있을 때만.
- **옮길 자리**: 지금 코드에 남은 자리는 `tools/check_transitions_moves.txt`(줄 꼴 `<파일> <함수> <규칙> <모델|?>`)에 둔다. 목록 밖 위반도, 옮겨서 사라진 목록 줄도 실패다(`--list` 로 지금 자리를 찍는다). 넷을 모두 옮겨 비었다.
- CI(`pr-check`)가 `check_tenancy.py` 옆에서 돌린다. 시작 검사 `kit_core.E121` — 관리 화면에 등록된 대상 모델의 상태 열이 `readonly_fields` 밖이면 오류(`django.contrib.admin` 을 깔았을 때만).

## 운영 설정 `core.ops`

업무 정책값(예약 취소 마감, 수수료 bp)을 재배포 없이 바꾸고 이력을 남긴다. 배포 설정(`SANDCORP_KIT` — 환경마다 다른 것·비밀·바깥 주소)과 겹치지 않는다.

### 선언

`ops_setting(name, kind, *, default, scope, label, read_scope=None)` 을 앱의 `ops.py` 에 둔다. `kit_core` 앱 적재 때 `autodiscover_modules("ops")` 로 모아 `OPS` 사전에 넣는다.

| 규약 | 내용 |
|---|---|
| 이름 | `<모듈>.<…>` 소문자(`[a-z][a-z0-9_]*` 토막 둘 이상). 겹침·틀린 이름·기본값 범위 밖은 설정 오류(`KitConfigError`) |
| 비밀 | 선언할 수 없다 — 이름 토막(`.`·`_` 로 가른 낱말) 하나가 `secret`·`password`·`passwd`·`pwd`·`token`·`key`·`apikey`·`privatekey`·`credential`(뒤에 `s` 붙어도)이면 설정 오류 — `x.solapi_key`·`x.api_token`(`test_bad_declaration_is_config_error`) |
| 형식(저장 모양) | `Int(min, max)`(정수, bool 아님)·`Decimal(min, max, places)`(글 `"1.50"` — 자릿수 넘침은 `out_of_range`)·`Bool()`·`Choice(values)`·`Text(max_len)`·`Duration(min, max)`(정수 초 — `timedelta` 도 받음) |
| `scope` | `global`(전역 행만) · `tenant`(테넌트 행 → 전역 행 → 선언 기본값) |

### 저장

| 표 | 칸 |
|---|---|
| `OpsSettings` | `scope_key`(`"*"` 전역, 아니면 테넌트 id — 유일 제약 `kit_core_opssettings_scope_key`)·`tenant`(null)·`values`(JSON)·`version` |
| `OpsSettingChange` | `scope_key`·`tenant`·`name`·`before`·`after`·`actor_user_id`·`actor_sub`·`via`(`web`·`api`·`cli`·`migration`)·`reason`·`at` — 바꾼 이름 하나에 행 하나 |

- 전역 행은 마이그레이션 `kit_core.0003_ops_settings` 가 만든다(되돌리면 표와 함께 없다).
- 유일 키는 기본 키와 `scope_key` 둘뿐이다(MySQL 시험이 `information_schema.STATISTICS` 로 확인).
- 직접 ORM 쓰기는 상태 쓰기 검사기가 막는다(열 전부가 보호 열, `GUARDED`). 관리 화면은 `ReadOnlyAdmin`(추가·변경·삭제 권한 없음) — 아니면 `kit_core.E121`.
- 존재 검사: 시스템 점검(`Tags.database` — `manage.py check --database default` 로 배포 뒤 돈다)은 경고만 낸다. `migrate` 도 적용 전에 DB 와 함께 이 점검을 돌리므로 막지 않는다 — `kit_core` 마이그레이션이 남았으면 `kit_core.W131`, 다 적용했는데 전역 행이 없으면 `kit_core.W132`(복구 `kit_ops restore-global` — 0003 이 이미 적용돼 `migrate` 로는 행이 안 생긴다), DB 에 닿지 못하면 `kit_core.W133`. 배포 점검을 실패로 끝내려면 `--fail-level WARNING`. 강제는 `/readyz` `checks.ops`(503)와 쓰기 409 `ops_not_migrated`(전역 행이 없으면 메시지에 `kit_ops restore-global`).
- 복구 `kit_ops restore-global`(`core.ops.restore_global_row`): 전역 행을 빈 값·`version=0` 으로 다시 만든다(있으면 그대로). 표가 없으면 `ops_not_migrated`.

### 쓰기 `update_ops_settings(principal, {name: value}, *, tenant, reason, entry=None)`

한 `transaction.atomic()`: 표·전역 행 확인 → (테넌트면) 행 upsert(`bulk_create(update_conflicts=True, update_fields=["scope_key"])`, `unique_fields=["scope_key"]` 는 `supports_update_conflicts_with_target` 일 때만) → 범위 행 `SELECT … FOR UPDATE` → 바뀐 이름만 `version+1`·이력 → 감사 → 신호. 값이 하나도 안 바뀌면 아무것도 쓰지 않는다.

| 입력 | 결과 |
|---|---|
| 빈 값 | 400 `invalid_args`(`fields.values=["required"]`) |
| 등록부 밖 이름 | 400 `unknown_setting`(`fields={이름: ["unknown_setting"]}`) |
| 형식·범위 밖 | 400 `invalid_args`(`fields={이름: ["out_of_range"|"invalid_type"]}`) |
| 전역 전용 이름 + 테넌트 | 400 `invalid_args`(`fields={이름: ["global_only"]}`) |

하나라도 틀리면 아무것도 바꾸지 않는다.

**쓰기 행렬** — 함수 안에서 판정한다(뷰·명령·관리 화면이 따로 판정하지 않는다).

| 주체 | 테넌트 값 | 전역 값(`tenant=None`) |
|---|---|---|
| 사람(`kind=user`, `via` ∈ web·api) | 주체 테넌트 = 대상(아니면 404 `not_found`) + `kit_settings.update`(+ 값의 `read_scope`) — 없으면 403 `insufficient_scope` | 403 `forbidden` |
| `system` + 진입점 표지(`trusted_entry("cli"|"migration")`) | 됨(이력 `via` = 표지) | 됨 |
| AI·MCP·작업·OAuth 클라이언트·표지 없는 `system` | 403 `forbidden` | 403 `forbidden` |
| perm 미설치 | 사람은 501 `feature_unavailable`(`module: perm`) | 관리 명령만 |

- `TrustedEntry` 는 `trusted_entry()` 로만 만든다(직접 만들면 `TypeError`). 검사기 S006 이 부르는 자리를 관리 명령·마이그레이션으로 묶는다.
- **무결성 오류**: `core.integrity.is_violation(error, OpsSettings, "kit_core_opssettings_scope_key")` 만 처리한다 — 이름은 PostgreSQL `diag.constraint_name`, MySQL 1062 글의 키, SQLite 열 묶음 → 모델 제약. 다른 제약의 `IntegrityError` 는 그대로 올린다. MySQL 교착(1213)은 `Transient`(503, 재시도 없음).
- **감사**: `kit_audit` 이 있으면 같은 트랜잭션에서 `record_change("core.ops_setting.update", target_type="kit_core.OpsSettings", target_id=<scope_key>, changes={이름: [before, after]}, meta={reason, via, version})` 한 행. 실패하면 설정·이력도 롤백된다. 없으면 이력만.
- **신호** `kit_ops_setting_changed(tenant_id, changes, via)` — 트랜잭션 안에서 한 번.

### 읽기 `SETTING.get()`

| 규약 | 내용 |
|---|---|
| 값 | `tenant` 키: 테넌트 행 → 전역 행 → 선언 기본값. `global` 키: 전역 행 → 기본값. 테넌트는 지금 문맥(`current_tenant_or_none` — 단일 모드는 기본 테넌트). 파이썬 값으로 돌려준다(`Decimal`·`timedelta`) |
| 다시 검사 | 저장 값을 지금 선언으로 다시 검사한다(`Kind.load`). 범위 밖·형식 틀림이면 다음 단계로 넘어가고 운영 로그 `sandcorp_kit.ops` 경고 |
| 마이그레이션 전 | 표가 없으면 선언 기본값 + 운영 로그. 읽기는 savepoint 안에서 해 바깥 트랜잭션을 깨지 않는다. 표가 있는데 난 DB 오류는 그대로 올린다 |
| `resolve(tenant_key)` | 값·저장 모양·출처(`tenant`·`global`·`default`) — `GET`·`kit_ops list` 가 쓴다 |

**스냅숏 `ops_scope()`** — ContextVar 범위. 들어갈 때 새 스냅숏, 나올 때 이전 범위를 토큰으로 복원(중첩 가능).

| 규약 | 내용 |
|---|---|
| 키 | `{테넌트 id 또는 None: (전역 행 값, 테넌트 행 값)}`. 범위 안 첫 `get()` 이 그 테넌트의 `WHERE scope_key IN ('*', <id>)` 한 번. `with_tenant` 로 테넌트를 바꾸면 그 테넌트가 따로 한 번 — 다른 테넌트 값을 쓰지 않는다 |
| 범위 밖 | `get()` 마다 DB |
| 여는 곳 | `TenantMiddleware`(요청마다), 워커(Outbox 행마다 — 구독 배달 `core.event` 도 Outbox 행이다), `kit_jobs`(`JobRun` 마다 — 테넌트 하위 실행 포함), `KitCommand`(명령 하나) |
| 비동기 | 스냅숏은 변경 불가 사전을 통째로 갈아 끼운다. 자식 task 는 ContextVar 복사로 같은 범위 객체를 보고, 자식이 연 범위는 부모에 새지 않는다 |
| 쓰기 뒤 | `update_ops_settings` 가 값을 바꾸면(행 저장 뒤) 지금 범위와 **바깥 범위 전부**의 스냅숏을 버리고 그 범위가 끝날 때까지 `get()` 마다 DB 에서 읽는다(전역 값 변경이 모든 테넌트 fallback 에 닿는다). 같은 범위 객체를 보는 자식 task 의 쓰기도 같다. 커밋 뒤에도 다시 만들지 않는다 — 바깥 롤백 뒤 옛 값이 보인다 |
| 캐시 | 프로세스 간 캐시 없음 |

**보기** — `GET /kit/ops/settings` → `{"tenant": slug|null, "settings": [{name, label, scope, kind, value, source, hidden}]}`(이름 순). 테넌트는 요청 문맥이고, 주체의 테넌트가 다르면 404. `read_scope` 가 있는 값은 주체가 그 스코프가 없으면(perm 미설치면 늘) `value`·`source` 가 `null`, `hidden: true` — 이름·형식은 보인다. `value` 는 저장 모양(Decimal 글·Duration 초). `kit_ops list [--tenant <slug> | --global]` 은 `<범위> <이름>=<JSON 값> (<출처>)` 줄이고(빼면 단일 모드는 기본 테넌트, 다중 모드는 전역), 운영자 셸이라 숨기지 않는다.

### 입구

HTTP 는 `api.add_router("kit/ops/", ops_router(principal_of))`(`sandcorp_kit.core.http`, extra `ninja`).

| 입구 | 성공 시험 | 거부 시험 |
|---|---|---|
| `PATCH /kit/ops/settings` `{"values", "reason"?, "tenant"?}`(`tenant` 빼면 요청 문맥, slug, `null` 은 전역) | `test_core_ops.py::test_owner_patch_writes_tenant_value_history_audit_signal`, 데모 `test_ops_settings_demo.py` | `test_viewer_without_scope_is_403`·`test_read_scope_value_needs_that_scope_too`·`test_other_tenant_is_404`·`test_human_global_write_is_403`·`test_global_only_key_with_tenant_is_rejected`·`test_unknown_or_out_of_range_changes_nothing`·`test_perm_not_installed_is_501`·`test_system_principal_in_http_view_is_refused` |
| `manage.py kit_ops set <이름>=<값>… (--tenant <slug> \| --global) --reason <까닭>`(값은 JSON 리터럴, 아니면 글) | `test_kit_ops_set_tenant_and_global`(이력 `via=cli`, `actor_sub=cli:kit_ops`) | `test_kit_ops_set_refusals`(없는 테넌트·`global_only`·범위 밖 → 종료 코드 1) |
| 관리 화면 | 읽기 전용 등록(`OpsSettingsAdmin`·`OpsSettingChangeAdmin`) | `test_admin_post_is_refused`(POST → `PermissionDenied`)·`test_writable_admin_is_e121` |
| 데이터 마이그레이션 `migrate_values(apps, {name: value}, *, tenant_slug=None, reason, declared={name: Declared(kind, scope)})` — 역사적 모델, 고정 선언으로 검사, 이력 `via=migration`, 감사 없음 | `test_migrate_values_uses_fixed_declaration`(지금 선언이 좁아도 돎, 이력 1행) | 고정 선언 밖 이름 → `KitConfigError` |
| 직접 ORM 쓰기 | — | 검사기 `test_check_transitions_ops.py`(S001–S006) |
| 읽기 `get()` | `test_core_ops_read.py::test_get_falls_back_tenant_then_global_then_default`·`test_ten_gets_in_scope_are_one_select`·`test_tenant_loop_reads_once_per_tenant_and_never_reuses`, 데모 `test_teacher_reads_academy_deadline_and_booking_code_sees_it` | `test_stored_value_outside_declaration_falls_to_next_step`·`test_get_before_migration_is_default_and_logs` |
| 읽기 `GET /kit/ops/settings` | `test_get_lists_values_sources_and_kinds`, 데모 | `test_get_hides_read_scope_value_without_that_scope`·`test_get_refusals`(익명 401·다른 테넌트 회원 403·다른 테넌트 주체 404) |
| 복구 `kit_ops restore-global`(사라진 전역 행) | `test_lost_global_row_does_not_block_migrate_and_kit_ops_restores_it`(만듦·있으면 그대로) | 표 없음 → `ops_not_migrated` |
| 읽기 `kit_ops list` | `test_kit_ops_list_tenant_and_global` | `test_kit_ops_list_refusals`(없는 테넌트·이름=값 받음·`set` 범위 없음 → 종료 코드 1) |

주체 줄 거부: `test_non_human_without_trusted_entry_is_refused`(ai·mcp·job·client·표지 없는 system)·`test_job_body_with_system_principal_is_refused`·`test_trusted_entry_cannot_be_forged`. 원자성: `test_audit_failure_rolls_back_everything`·`test_without_audit_module_history_only`·`test_outer_rollback_leaves_nothing`·`test_other_integrity_error_is_not_swallowed`·`test_concurrent_first_tenant_writes_both_land`(PostgreSQL·MySQL). 스냅숏 쓰기 뒤: `test_write_in_scope_drops_whole_snapshot_and_commit_shows_new`·`test_outer_rollback_shows_old_value`·`test_nested_inner_write_makes_outer_read_db`·`test_child_task_shares_scope_and_its_write_reaches_parent`·`test_asyncio_child_task_sees_parent_scope_and_its_own_scope_does_not_leak`·`test_next_scope_takes_new_snapshot`. 범위 연결: `test_tenant_middleware_opens_scope_per_request`·`test_worker_opens_scope_per_outbox_row`·`test_kit_jobs_tenant_sub_runs_each_open_scope`·`test_kit_command_opens_scope_per_command`. 마이그레이션 되돌림: `test_migration_rollback_then_forward`(0002 로 → readyz `not_migrated`·`W131`·쓰기 409 → 점검을 켠 `migrate` 로 0003 → 전역 행 하나, 그 행을 지우면 `W132` → `kit_ops restore-global`). 전역 행 분실 복구: `test_lost_global_row_does_not_block_migrate_and_kit_ops_restores_it`(W132 는 경고·`migrate` 통과·`kit_ops set --global` 409 → `restore-global` → 쓰기 됨).

호환 벡터: 해당 없음 — 새 도구(옮기는 지금 동작이 없다).

## 확장 — Slot·Adapter·Registry

바깥 구현(알림 채널 등)을 꽂는 자리. `sandcorp_kit.core.ext` 는 표준 라이브러리·Django·키트 코어만 import 한다(extras 는 어댑터 모듈 안에서만). 벡터 [`vectors/core/ext/`](../vectors/core/ext/)(`registry.json`·`registries.json`·`slot.json`), 이전 전 동작 [`vectors/core/compat/notify-channel/`](../vectors/core/compat/notify-channel/)·[`vectors/core/compat/ai-provider/`](../vectors/core/compat/ai-provider/)·[`vectors/core/compat/registry/`](../vectors/core/compat/registry/).

### 선언

- `Slot[T](name, interface, *, fake, adapters, cardinality="single"|"keyed", keys=None, required=False|[키], default=None|"이름"|{키: 이름}|SAME_NAME, capabilities=(), requires={키: [능력]}, fallback={키: 대체 키}, per_tenant=False, used_keys=None)`. `used_keys` 는 열린 keyed 자리에서 설정이 부르는 키(예: `AI.ROUTES` 의 제공자 이름)를 돌려주는 함수 — 점검·기동·`kit_slots list`·health 가 `SLOTS` 의 키와 함께 이 키들의 바인딩도 본다. 이름은 `<모듈>.<자리>`, 겹치면 `RegistryConflict`. `adapters` 는 이름 → 점 경로 문자열(이름표 — 어댑터 모듈을 import 하지 않는다), `fake` 는 그 가운데 fake 어댑터 이름.
- 앱마다 `<앱>/slots.py` 에 `SLOTS = Slots("<앱>", [자리…])`. 코어 `ready` 가 모든 앱의 `slots` 모듈을 찾는다. 고객 어댑터는 고객 앱 `slots.py` 에서 `slot.adapter("이름", "점.경로")`.
- `Adapter`: `name`, `fake: bool`(**반드시** 선언), `capabilities`, `required_options`, 생성자 `(options, *, account: AccountRef)`, `health() -> Health(ok|degraded|down|unknown)`(기본 fake `ok`, 그 밖 `unknown`). `AccountRef(slot, adapter, alias, id)` — 비밀 없음.

### 설정

- `SLOTS[자리]`: 단수는 바인딩 하나, keyed 는 {키: 바인딩}. 바인딩은 어댑터 이름(계정 `default`) 또는 `{"adapter": 이름, "account": 별칭}`.
- `ADAPTERS[자리][어댑터][별칭] = {"ID": "<불변 바깥 계정 id>", "OPTIONS": {...}}`. 같은 (자리, 어댑터) 안에서 `ID` 가 겹치면 구조 오류. 항목 없는 `default` 별칭은 빈 옵션.
- `DEMO_MODE`·`DEMO_LIVE`·`ALLOW_FAKE`·`TESTING`. 「fake 허용」 = `DEMO_MODE` 또는 `ALLOW_FAKE` 또는 `TESTING`. **`DEBUG` 는 보지 않는다.** 값은 `True`·`False` 만 — 문자열·숫자(`"false"`·`"1"`)는 `SlotMisconfigured`(점검 `policy`).

### 공통 해석 경계

어댑터 인스턴스가 생기거나 바인딩이 받아들여지는 모든 길이 같은 함수(`core/ext/boundary.py`)를 지난다.

| 단계 | 내용 | 오류 |
|---|---|---|
| ① 선언 | 설정 `SLOTS`(키 단위) → Slot `default` → Slot `fake`(빈 `required` 는 fake 로 떨어지지 않음). 계정 별칭 → `ID`·`OPTIONS` | `UnknownKey`(`KeyError` 도)·`UnknownAdapter`(등록된 이름 목록)·`UnknownAccount`·`SlotEmpty`·`SlotMisconfigured` |
| ② 테넌트 | 다중 테넌트(`TENANCY=multi`)의 `per_tenant` 자리: 문맥 테넌트의 `SlotBinding`(있으면 출처 `tenant`)이 설정보다 먼저. 고른 계정의 `TENANTS`(slug 목록·`"*"`)에 문맥 테넌트가 없으면 거부 + 보안 기록 `core.slot.denied`. 단일 테넌트는 바인딩을 보지 않고 `TENANTS` 를 기본 slug 로 본다. 바인딩 없이 설정 계정으로 정하는 웹훅 주소 등록(`register_endpoint`)도 ②(`entrance=webhook`) | `SlotTenantRequired`(문맥 없음)·`BindingNotAllowed`(`TENANTS` 밖) |
| ③ import | 고른 어댑터 모듈만 | `AdapterImportError`(extras 를 설치하라는 말) |
| ④ 구조 | 인터페이스 메서드 이름·매개변수 이름·종류, `capabilities` ⊆ 자리, 키의 `requires`, `fake` 선언, `Fake…` 이름에 `fake=False` 아님(클래스마다 캐시), `required_options` ⊆ 계정 `OPTIONS`(빈 값은 없음) | `AdapterMismatch` |
| ⑤ 정책 | `DEMO_MODE` 인데 fake 아님, `DEMO_MODE`+`DEMO_LIVE`, fake 인데 「fake 허용」 아님. override 인스턴스도 해석할 때마다 다시 | `DemoModeViolation`·`FakeNotAllowed` |
| ⑥ 생성 | ①–⑤를 지난 뒤에만 `cls(options, account=…)` — 해석마다 새 인스턴스 | |

모든 오류는 `SlotMisconfigured`(설정 오류 `KitConfigError`) 아래 — 「오류 계약표」 설정 오류대로 HTTP 500 `internal_error`·워커 `dead`+운영 알림·관리 명령 종료 1.

| 입구 | 경로 | 단계 |
|---|---|---|
| HTTP 요청 | 요청 처리 중 `slot.resolve(키)` | ①–⑥ |
| 워커 | Outbox 처리기의 `resolve`(알림 `notify.send`), 자동화 규칙 `ai.rules`(`rules.process` — 설정 오류면 걸림 `failed`·`misconfigured`, 운영 알림 `worker ai.rules`, `AiRun` 0) | ①–⑥ |
| 관리 명령 | 모든 명령·셸의 `resolve`, `kit_slots list`·`kit_check` | ①–⑥ / ①–⑤ |
| 점검 | system check `kit_core.E151`(구조)·`kit_core.E152`(정책, `check --deploy` 포함) | ①–⑤(생성 없이) |
| WSGI·ASGI 기동 | `sandcorp_kit.core.wsgi.application`·`sandcorp_kit.core.asgi.application` — check 를 돌지 않는 gunicorn·uvicorn·daphne 도 키트 오류(E 수준)면 `KitConfigError` 로 기동하지 않는다 | ①–⑤ |
| 시험 override | `slot.override({키: 인스턴스})`·`Registry.override`·`isolated()` — `TESTING` 일 때만(`TestingOnly`), 넣는 인스턴스는 ④·⑤ | ④·⑤ |
| health | `kit_check --health`·(M14) `kit_watchdog` — 대상마다 `boundary.build`(키 없는 계정) 또는 `resolve`. 경계에서 걸린 대상은 만들지 않고 `unknown` | ①–⑥ |
| bind | `bindings.bind()`·`unbind()`·`assign()` 하나 — `kit_slots bind`·`unbind`·`assign`·관리 화면·시험이 모두 이것. 거부는 사람 입력 오류로: ①·③–⑤ → `invalid_binding` 400(`fields={"adapter"\|"account": [<원래 클래스 snake_case>]}`), ② → `account_not_allowed` 403(보안 기록 `entrance=bind`·`assign`). 단일 테넌트의 `bind` 는 설정 오류 `SingleTenantBinding`(바인딩을 읽지 않으니 저장하지 않는다 — 설정 `SLOTS` 로), 남은 바인딩 행은 `kit_check` 문제 | ①–⑤(생성 없이) |
| 기록 조회 | `slot.resolve_recorded(키, tenant=, adapter=, account_id=)` — 기록의 (어댑터, 계정 `ID`) → 지금 설정의 별칭(없으면 `RecordedAccountMissing` — 다른 계정으로 대신하지 않는다), 지금 바인딩은 보지 않는다 | ①·②(`entrance=recorded`)·③–⑥ |

점검은 설정 바인딩 전부를 본다. `default` 로 채운 키는 계정 항목이 있을 때만 계정 옵션(④ `required_options`)을 본다 — 쓰지 않는 기본 채널 때문에 기동이 막히지 않게(그 키를 해석하면 `resolve` 가 막는다).

### 테넌트 바인딩

- 계정 `TENANTS`: `ADAPTERS[자리][어댑터][별칭]["TENANTS"]` — slug 목록 또는 `"*"`. 다중 테넌트의 `per_tenant` 자리 계정은 필수(없으면 `kit_core.E151`), 그 밖에서 생략하면 `"*"`. 항목 없는 `default` 별칭(fake·smtp 처럼 계정이 필요 없는 어댑터)은 모두 허용.
- `SlotBinding`(테넌트 행): `(tenant, slot, key)` 유일, `adapter`·`account`(별칭만 — 비밀 없음)·`updated_at`. 바꿀 때마다 감사 `core.slot_binding.changed`(`changes.binding: [전, 후]`, `meta.via`).
- 해석 순서: 테넌트 바인딩 → 설정 `SLOTS` → Slot `default` → `fake`. `describe`·`supports` 는 문맥 테넌트가 있을 때만 바인딩을 본다(문맥 없는 `kit_slots list` 가 거부되지 않게).
- 계정 고정: 외부 효과 기록(`Message`)은 첫 외부 효과 전에 `slot.pin(키) -> AccountRef` 로 (어댑터, 계정 `ID`)를 같은 저장에 적는다. 재시도·상태 조회·웹훅은 `resolve_recorded` 로 그 계정만 쓴다.
- 미확정 기록: 모듈이 `bindings.RECORDS`(`core.ext.records`)에 `RecordSource(pending, unassigned, assign)` 을 등록한다 — `kit_slots accounts`·`unassigned`·`assign` 과 `kit_check` 가 쓴다.

입구: `slot.resolve(키)`, `slot.describe(키) -> Binding(slot, key, adapter, account, source, fake)`(생성 없음, `source`: settings·default·implicit_fake·override), `slot.supports(능력, 키)`, `slot.chain(키)`(대체 사슬, 고리는 점검 오류).

### Registry

`Registry[K, V](name, *, identity=같은 값, validate=None)` — 코드로 등록하는 이름 목록.

- `register(key, value, replace=False)`: `identity` 가 같으면 갱신(순서 유지, 모듈 재적재), 다르면 `RegistryConflict`(`ValueError` 도). `validate` 는 `register`·`replace`·`override` 가 모두 지난다.
- 봉인: 모든 앱 `ready` 뒤 등록·새 Registry 는 `ImproperlyConfigured`(Django 하위 `RegistrySealed`). system check 의 오류 코드 수집(모든 키트 모듈 import)은 설치하지 않은 키트 앱의 등록부를 부르는 모듈(예: jobs 없이 `mcp.jobs`)을 이 오류(새 Registry)로 알아보고 건너뛴다. 설치한 앱 모듈이 적재 뒤 기존 등록부에 등록하면 `kit_core.E102`.
- `override(entries, clear=False)`: `TESTING` 일 때만, 들어간 반대 순서로만 닫힌다.
- 봉인 뒤라도 활성 `override` 층이 있으면(`TESTING`) 등록은 맨 위 층으로 들어가고 층이 닫히면 사라진다 — 시험 모듈이 import 때 하는 선언용.
- 값은 읽기 전용 `Mapping`(`in`·`[]`·`get`·`items()`). 순서는 등록 순서.
- 시험 도구 `core.ext.testing`: `isolated()`(초기 탐색 상태로 되돌림 — 키트 conftest autouse), `unsealed()`(시험이 자기 Slot·Registry 를 만들 때), `for_this_test(cm)`(`override` 를 그 시험 끝까지 유지 — `isolated()` 가 닫는다). 시험은 등록부 내부(`_handlers` 등)를 `monkeypatch` 하지 않는다.
- `code_identity(func) = (__module__, __qualname__)` — 모듈을 다시 적재해 생긴 새 함수 객체는 겹침이 아니다.

키트 등록부(각 앱 `ready` 가 등록 모듈을 import 한 뒤 봉인). 벡터 `registries.json`, 이전 전 조회 동작 `compat/registry/lookup.json`.

| 이름 | 키 | identity(같으면 갱신) | validate | 선언 |
|---|---|---|---|---|
| `mcp.tools` | 도구 이름 | (이름, 처리 함수) | 키=이름, 이름 형식, 예약 인자 `confirm_token`, 구체 스코프, `approval` | `@tool` |
| `ai.actions` | action 키 | (키, `execute`) | 키 일치, 구체 스코프 | `@action` |
| `ai.operators` | 연산자 이름 | 함수 | 빈 이름·호출 불가 거부 | `@operator` |
| `core.outbox.handlers` | topic | 처리기 클래스(`FunctionHandler` 면 그 함수까지) | 빈 topic, `send`·`lookup`·`failed` 메서드 | `outbox.register` |
| `jobs.jobs` | 작업 키 | 본문 함수 | 키 일치, `missed`·`scope` 값, `timeout` ≥ 1초, `retries` ≥ 0 — `JobDeclarationError`(`KitConfigError`·`ValueError`) | `@periodic` |
| `sheets.sheets` | 시트 키 | (키, 모델) | 키 일치, `save_row`, upsert 의 `UniqueConstraint(tenant, *key_fields)` | `sheets.spec.register` |
| `core.transitions.machines` | (모델 라벨, 열) | (모델 라벨, 열, 오류 클래스, 상태 종류, `initial`, 간선) | 열거형 대조·끝 상태 간선·`initial` | `StateMachine` 선언 |
| `core.ops` | 설정 이름 | (이름, 모듈) | 이름 형식·비밀 이름 금지·`scope`·기본값 형식 | `ops_setting` |
| `core.events.subscribers` | (이벤트 이름, 그룹) | (이름, 그룹, 함수) | 그룹 형식, 위치 `subscribers.py`(`TESTING` 일 때만 시험 모듈 허용) | `@subscriber` |

`kit_slots list` 는 자리 표 뒤에 이 이름과 항목 수(그리고 각 자리의 어댑터 이름표 `slot:<자리>`)를 낸다.

입구: 앱 적재(`ready` → 선언 → 봉인, 틀린 선언·겹침은 기동 실패), 시험 `override`·`for_this_test`, 관리 명령 `kit_slots list`. HTTP·워커는 읽기만 — 해당 없음.

### 자리 `ai.provider`

`Slot[LlmProvider]("ai.provider", keyed(열림), default=SAME_NAME, fake="fake", adapters={anthropic, openai, fake}, used_keys=AI.ROUTES 의 제공자)`. 경로 `이름:모델` 의 `이름` 이 키 — 바인딩이 없으면 같은 이름의 어댑터(계정 `default`), 별칭 바인딩(`{"mine": {"adapter": "openai", "account": "main"}}`)은 그 계정으로. 계정은 `ADAPTERS["ai.provider"][어댑터][별칭]`(`API_KEY`·`BASE_URL`). 해석은 `service.run` 이 예약·기록 전에 한다 — 설정 오류면 `AiRun` 행·예약액 0. 시험은 `llm_provider.override({"fake": FakeProvider()})`. 연결 응답(`GET /kit/ai/connections`)은 `describe` 로 `Adapter.fake` 만 읽는다(생성·health 0 — 고객 fake 어댑터도 `fake`).

### health

`Adapter.health()` 의 호출 규칙(`core/ext/health.py`). 기동(system check·WSGI·ASGI·기본 `kit_check`)은 부르지 않는다.

- 대상: 자리마다 유효 바인딩과 `ADAPTERS` 의 계정 — (자리, 어댑터, 계정 `ID`)로 중복 제거. 시험 override 인스턴스는 그대로.
- 호출 하나의 절대 기한 3초(`DEADLINE` — 데몬 스레드, 넘으면 버리고 `down`), 동시 4, 한 번의 전체 예산 20초(넘은 대상 `unknown`). 예외는 `down`(원인은 예외 클래스 이름만).
- 같은 계정은 15분 안에 다시 부르지 않는다(마지막 결과). `degraded` 면 그 계정의 다음 간격을 두 배로(최대 4시간). 마지막 결과는 **프로세스 안**에만 있다 — 워커·웹 프로세스가 여럿이면 프로세스마다 따로 부르므로 계정 하나의 health 호출은 프로세스 수만큼 늘 수 있다(공유 저장은 두지 않는다).
- 결과 `detail` 은 상태코드·관문 거부 사유만 — 비밀·응답 본문 없음.

| 어댑터 | 끝점(읽기, 과금·발송 없음) | 결과 |
|---|---|---|
| anthropic | `GET {BASE_URL}/v1/models`(`x-api-key` — `FEDERATION` 이면 `authorization: Bearer`·`anthropic-version`) | 2xx `ok`, 429 `degraded`, 그 밖·관문 거부(사설 주소 등)·연결 실패 `down` |
| openai | `GET {BASE_URL}/v1/models`(`Authorization: Bearer`) | 같음 |
| solapi | `GET {BASE_URL}/messages/v4/list?limit=1`(HMAC 서명) | 같음 |
| smtp | 없음 | `unknown` |
| fake | 없음 | `ok` |

전송기는 `configured` `<자리>/<어댑터>/health` · `HEALTH` 한도(3초), 키·서명은 그 끝점의 `GET` 에만. 시험: `test_core_ext_health.py`.

### 관리 명령

`manage.py kit_check [--health] [--deploy]` — `--deploy` 는 배포 점검 [ops.md](ops.md). 기본: 모든 자리의 ①–⑤ 문제, DB `SlotBinding` 전부의 ①–⑤·②(`<id> <자리> [<테넌트>]: …`), 미확정 기록이 가리키는 계정 `ID` 가 설정에 없음(E151)을 `kit_core.E151`(구조)·`E152`(정책·`TENANTS` 밖) 줄로 내고 있으면 종료 1(네트워크 없음). system check 는 DB 를 읽지 않으므로 바인딩 행은 `kit_check`·해석만 본다. `--health`: 그 위에 health 표(slot·adapter·account·status·detail) — `down` 은 실패(종료 1), `degraded`·`unknown` 은 경고.

`manage.py kit_slots list` — 열: slot·key·adapter·account·source·fake·capabilities·problem, 이어 Registry 이름·항목 수. 어댑터를 만들지 않고 비밀을 내지 않는다. 키마다 ①–⑤를 돌아 문제를 그 줄에 적고, 하나라도 있으면 표를 다 낸 뒤 종료 1.

- `kit_slots bind <tenant> <slot> [<key>] <adapter> --account <별칭>` · `unbind <tenant> <slot> [<key>]` — `bindings.bind`·`unbind`(`via=kit_slots`).
- `kit_slots accounts` — 열 slot·adapter·account_id·alias·tenant·source·pending: 계정 `ID` 별 미확정 기록 수(옛 계정 항목을 지워도 되는지). 설정에 없는 `ID` 는 alias `(설정에 없음)`.
- `kit_slots unassigned` — 계정이 빈 옛 기록(source·tenant·slot·key·id). notify: `sending`·`accepted`·`unknown` 메시지, 한 번 시도한 `queued`(`attempts>0`) 메시지와 계정 없는 웹훅 엔드포인트(새 `queued` 는 첫 발송이 고정한다). 계정이 빈 옛 `sending`·`accepted` 는 지금 바인딩으로 다시 보내거나 재조회하지 않는다 — `unknown`(`설정 오류(RecordedAccountMissing)`) + 운영 알림, `assign` 으로 정한다.
- `kit_slots assign <tenant> <slot> [<key>] <adapter> --account <별칭>` — 그 테넌트·키의 미배정 기록에 계정을 적는다. 경계는 bind 와 같다. 감사 `core.slot_binding.changed`(`changes.assigned`, `meta.count`).

### 정적 검사 `tools/check_adapters.py`

어댑터는 경계만 만든다. `A001` 어댑터 클래스 직접 호출, `A002` 별칭(`X = 클래스`·`import … as X`·사전·목록에 담기), `A003` `partial`·`getattr("클래스")`(상수 조립 포함)·`vars(m)["클래스"]`·`m.__dict__[…]`·`import_string`·`import_module` 로 어댑터 얻기, `A004` `slots.py` 의 어댑터 모듈 import, `A005` `type(x)(…)`·`x.__class__(…)`. 어댑터 클래스 = `Adapter` 를 (간접) 상속한 키트·고객 클래스와 `slots.py` 이름표의 클래스. 예외: `core/ext/boundary.py`·`core/ext/testing.py`·`tests/`. 줄 끝 `# check_adapters: allow — <까닭>`. 흔한 꼴만 잡는다 — 변수에 든 이름·실행 중 조립한 import 같은 동적 경로는 실행 중 경계가 잡는다: `TESTING` 이 아니면 경계(`adapter.make`) 밖 `Adapter.__init__` 은 `AdapterOutsideBoundary`.

## 상태 백엔드

키트가 프로세스 메모리나 DB 에 두던 상태를 포트 셋으로 나누고 백엔드 하나로 고른다. 키트 코드는 `sandcorp_kit.core.state` 의
`refresh_store()`·`distributed_lock()`·`kit_cache()` 만 거친다 — HTTP·관리 명령·워커 어느 입구든 같은 포트를 지난다.

```python
KIT_STATE_BACKEND = "db"                   # 기본 | "redis" | "memory"
KIT_STATE_BACKENDS = {"cache": "redis"}    # 선택: 포트별 부분 덮어쓰기(refresh · lock · cache)
KIT_STATE_REDIS_URL = "redis://redis.example.test:6379/0"   # redis 를 고른 포트가 있을 때 필수
KIT_STATE_REDIS_PREFIX = "kit"             # 선택: redis 키 접두(기본 kit)
```

Django 설정 이름이며 `SANDCORP_KIT` 안이 아니다. Django `CACHES` 는 따르지 않는다 — 키트 설정만 본다. redis 클라이언트는 extras
`redis`(`pip install 'sandcorp-kit[redis]'`)이고 처음 쓸 때 import 한다(없으면 `kit_core.E205`, 쓰려 하면 `StateBackendUnavailable`).

### 포트

| 포트 | 하는 일 | 호출 |
|---|---|---|
| `RefreshTokenStore` | 발급·회전·재사용 감지·스코프 축소·패밀리 폐기·만료 정리 | `start_family`·`lookup`·`find`·`rotate`·`undo_rotation`·`narrow_family`·`revoke_family`·`revoke_matching`·`client_pks_with_families`·`purge_expired` |
| `DistributedLock` | 이름 붙은 잠금, 소유자만 해제, 만료 | `acquire(name, ttl)`(기다리지 않는다)·`release(handle)`·`held(name, ttl, wait)` |
| `KitCache` | 키트의 휘발 상태 — 값·TTL·원자 증가 | `get`·`set`·`add`(없을 때만)·`delete`·`incr(key, ttl, by=1)`(고정 창 카운터 — `by` 만큼 원자 증가, 음수면 되돌림)·`incr_within(key, ttl, by, limit)`(`현재값 + by <= limit` 일 때만 원자 증가, 넘으면 아무것도 쓰지 않고 `None` — Redis 는 Lua 한 번) |

- 토큰은 원문이 아니라 해시(`auth.crypto.hash_secret`)로만 포트를 지난다. 어느 백엔드도 원문을 받지 않고, 로그·예외·감사 `meta` 에도 원문이 없다.
- 시각은 부르는 쪽이 `at` 으로 넘긴다(코어 `now()`). 잠금·캐시의 TTL 은 백엔드의 실시간이다.
- 회전(`rotate`)은 조회·사용 표시·후속 발급이 한 번에 원자적이다. 같은 토큰으로 동시에 오면 하나만 성공한다. 유예(`REFRESH_REUSE_GRACE`)의 재생은 그 패밀리의 클라이언트가 낼 때만 같은 후속 토큰을 돌려준다(0.5.0 계약). 그 밖의 재사용은 패밀리를 폐기하고 보안 기록 `auth.token.reuse_detected` 는 호출 쪽(`auth/issuer.py`)이 남긴다.
- 쓴 토큰의 재사용은 그 토큰이 저장소에 남아 있는 동안 패밀리 폐기로 이어진다(자기 만료가 지난 뒤에도 마찬가지). 얼마나 남는지는 백엔드가 다르다: db·memory 는 `purge_expired` 가 자기 만료 뒤에 지울 때까지, redis 는 그 토큰을 회전해 낸 후속 토큰의 만료(회전 시각 + 수명)까지다. 두 세대 앞 토큰은 redis 에서 그 다음 회전이 늘려 주지 않으므로 더 일찍 사라질 수 있다 — 그 뒤의 재사용은 INVALID 로 거절한다(폐기 없이).
- `rotate` 는 OK 일 때 이 회전의 표식 `rotation_id`(`Presentation.rotation_id`)를 준다. `undo_rotation(token_hash, successor_hash, rotation_id)` 는 **그 회전만, 아직 아무도 후속을 받아 가지 않았을 때만** 되돌린다(옛 토큰을 쓰이지 않은 것으로, 못 낸 후속은 지움). 표식이 다르거나(다른 요청이 만든 회전), 후속이 이미 쓰였거나, 다른 요청이 유예 재생으로 받아 갔거나, 회전한 적이 없으면 아무것도 하지 않고 False. 회전이 호출 쪽 DB 트랜잭션 안에서 일어나는 db 는 요청 롤백이 되돌리므로 항상 False 다(DB 에는 표식·재생 표시를 둘 열이 없고 새 마이그레이션을 만들지 않는다). 아래 「회전과 DB 트랜잭션」이 쓴다.

### 백엔드별 차이

| | db(기본) | redis | memory |
|---|---|---|---|
| 리프레시 저장 | `kit_auth` 표(`RefreshTokenFamily`·`RefreshToken`) — 새 마이그레이션 없음 | `HASH` 키(패밀리·토큰)와 사용자·클라이언트·테넌트 색인 `SET` | 프로세스 사전 |
| 회전의 직렬화 | 토큰·패밀리·클라이언트·사용자·테넌트 다섯 행 `SELECT … FOR UPDATE`(옛 `find_refresh_token` 과 같은 범위 — 사용자 비활성·클라이언트 정지와 잠금 순서가 정해져 교착하지 않는다) | Lua 스크립트 하나(조회·사용 표시·후속 발급) | 프로세스 잠금 |
| 만료 정리 | `purge_expired` 가 지운다 | 키 TTL 이 지운다(`purge_expired` 는 0). 회전은 쓴 토큰·패밀리·색인 `SET` 의 TTL 을 후속 토큰 수명까지 늘리고, 발급(`start_family`)도 색인 TTL 을 늘리기만 한다(더 짧은 만료의 새 패밀리가 살아 있는 다른 패밀리의 색인을 줄이지 않는다) | `purge_expired` 가 지운다 |
| 잠금 | 행이 있으면 그 행의 `select_for_update`(도메인 코드가 직접). 행이 없으면 PostgreSQL `pg_try_advisory_lock`·MySQL `GET_LOCK`(잠금마다 연결 하나가 수명 — 타이머가 `ttl` 에 닫는다. 아래 「행 없는 잠금과 연결 풀링」). SQLite 는 프로세스 잠금 | `SET NX PX` 와 소유자 토큰을 대조하는 Lua 해제. Redlock 이 아니다 — 서버 하나를 가정 | 프로세스 잠금 |
| 캐시 | 프로세스 안(새 표를 만들지 않는다) | `SET PX`·Lua 증가 — 프로세스가 나눈다 | 프로세스 안 |
| 프로세스 둘 이상 | 된다(리프레시·잠금은 DB 가 나눈다. 캐시는 프로세스마다) | 된다 | 안 된다 — 시작 때 거절 |
| 용도 | 기본·운영 | 프로세스·서버가 여럿이고 캐시도 나눌 때 | 시험·단일 프로세스 개발 |

- 키트가 DB 행이어야 해서 잠그는 곳(grant 판 `GrantVersion`, 토큰 행, 결산 주기 등)은 백엔드와 상관없이 그 행의 `select_for_update` 다 — 포트는 잠글 행이 없는 이름 잠금을 맡는다.
- 재발송 한도(`documents` 의 `code_sends`)와 로그인 잠금(`LoginFailure`)은 행 갱신과 한 트랜잭션이라 DB 열에 둔다(포트로 옮기지 않는다). JWKS 캐시(`auth/jwks.py`)가 `KitCache` 를 쓴다.
- redis 에서 `revoke_matching`(비밀번호 변경·grant 회수)은 DB 트랜잭션 안에서 불리지만 Redis 쓰기는 그 트랜잭션과 함께 되돌려지지 않는다 — DB 가 롤백돼도 폐기된 패밀리는 폐기된 채다(안전한 쪽).
- Redis Cluster·Sentinel 전용 처리는 하지 않는다. 기존 DB 데이터를 redis 로 옮기는 도구는 없다.
- 프로세스 점검 결과(`core.ext.health` 의 어댑터 health 메모 `_memo`)는 포트로 옮기지 않았다 — 프로세스마다 자기 어댑터를 따로 점검하는 값이고 나눌 상태가 아니다.

### 회전과 DB 트랜잭션

db 의 회전은 토큰 요청의 DB 트랜잭션 안에서 일어나 응답을 못 내면 함께 롤백된다. redis·memory 의 회전은 그 트랜잭션 밖에서 바로 반영된다. 그래서 인가 서버(`auth/server.py` `token`)는 요청을 `issuer.rotation_guard()` 로 감싼다.

| 끝 | db | redis·memory |
|---|---|---|
| 응답 생성·커밋이 예외로 실패 | 트랜잭션 롤백이 회전을 되돌린다 | 이 요청이 만든 회전을 `undo_rotation` 으로 되돌린다 |
| 회전한 뒤 오류 응답(4xx·5xx)으로 끝남 | 트랜잭션을 롤백으로 표시해 되돌린다 | 같다 — `undo_rotation` |
| 회전 앞에서 끝나는 4xx(`invalid_scope`·`invalid_target`·알 수 없는 토큰·클라이언트 불일치 등) | 회전이 없어 되돌릴 것이 없다 | 같다 |
| 재사용·재생(REUSED·REPLAY) | 기록하지 않는다 — 이 요청이 만든 회전이 아니다 | 같다 |

회전을 한 요청이 오류로 끝났다면 클라이언트는 새 토큰을 받지 못했으므로, 그 오류가 무엇이든(4xx 도 포함) 회전을 되돌려 같은 리프레시 토큰으로 다시 시도하게 한다. 클라이언트 잘못으로 나는 4xx 는 회전보다 앞(검증)에서 끝나 회전이 없으니 되돌릴 것도 없다 — 되돌림이 클라이언트가 만들어 낼 수 있는 입력으로 닿지는 않는다.
되돌림은 **이 요청이 만든 회전만, 아직 아무도 후속을 받아 가지 않았을 때만** 한다. 같은 유예(`REFRESH_REUSE_GRACE`) 안에서는 후속 해시가 옛 토큰에서 정해져 요청마다 같으므로 `(옛 해시, 후속 해시)` 쌍으로는 어느 요청의 회전인지 가릴 수 없다 — 그래서 회전마다 표식을 두고 되돌림이 표식을 대조한다. 다른 요청이 유예 재생으로 그 후속을 받아 갔다면(재생이 옛 토큰에 「넘겨 줬다」 표시를 남긴다) 되돌리지 않는다: 회전한 요청은 실패했지만 후속은 재생을 받은 클라이언트에게 살아 있고, 실패한 요청의 클라이언트도 옛 토큰으로 다시 내면 같은 후속을 유예 재생으로 받는다. db 에서 롤백을 기다리다 같은 토큰을 회전한 다른 요청의 커밋도 지우지 않는다(db 의 `undo_rotation` 은 아무것도 안 한다).
되돌림이 일어나면 보안 기록 `auth.token.rotation_undone`(`meta.family`, `meta.reason`=`rotation_undone`)을 남긴다 — 쓴 토큰을 다시 쓸 수 있게 하는 보안 상태 변경이라 사후에 추적할 단서가 필요하다. 토큰 원문·해시는 쓰지 않는다. 되돌리기 자체가 실패하면(백엔드 장애) 원래 실패를 가리지 않고 로그만 남긴다.
redis 에서 `revoke_matching` 도 같은 성질이다(위): 되돌려지지 않는다. `narrow_family`(갱신 때 패밀리 스코프 줄이기 — 스코프만 바꾸고, 없는 패밀리는 만들지 않는다)도 redis·memory 에서는 되돌려지지 않아 줄어든 채 남는다(안전한 쪽). 그때 감사 `auth.scope.narrowed` 는 DB 트랜잭션과 함께 사라질 수 있다.

### 행 없는 잠금과 연결 풀링

행이 없는 잠금(PostgreSQL `pg_try_advisory_lock`·MySQL `GET_LOCK`)은 세션 수준이라 잠금마다 따로 연 연결 하나를 `ttl` 동안 쓴다 — 잠금 하나가 DB 연결 하나다(`max_connections` 를 셀 때 동시에 잡힐 잠금 수를 더한다). 정상 경로는 해제 SQL 을 먼저 부르고 연결을 닫아 Django 5.2 PostgreSQL `pool` 옵션에서도 새지 않는다.
PgBouncer 의 트랜잭션 풀링(transaction pooling)에서는 잡기와 풀기가 다른 서버 연결로 가서 잠금이 새거나 풀리지 않을 수 있다 — 그 환경에서는 이 잠금을 쓰지 말고 `KIT_STATE_BACKENDS = {"lock": "redis"}` 로 둔다(PgBouncer 재현은 하지 않았다).

### redis 신뢰 경계

redis 를 고르면 리프레시 패밀리(`rt:` 키)와 외부 발급자의 서명 키 캐시(JWKS, `cache:` 키)가 그 Redis 에 놓인다. 그 Redis 에 쓸 수 있는 쪽은 패밀리를 위조(다른 사용자·클라이언트의 패밀리 만들기·폐기 해제)하고 JWKS 를 바꿔 서명 키를 주입해 토큰을 위조할 수 있다 — Redis 는 키트의 비밀 저장소와 같은 신뢰 수준으로 다룬다: 인증(`requirepass`·ACL)과 TLS(`rediss://`), 키트 전용 인스턴스 또는 접두·ACL 로 다른 앱과 분리, 네트워크 격리. 토큰 원문은 Redis 에 없다(해시뿐) — 읽을 수 있는 쪽이 토큰을 낼 수는 없다.

### memory 거절과 한계

`memory` 를 고른 포트가 있으면 시작 때 시스템 점검이 거절한다 — `DEBUG` 가 아니면 `kit_core.E203`, 다중 프로세스가 감지되면 `E204`. 감지는 이 프로세스가 볼 수 있는 단서뿐이다:
환경 변수 `WEB_CONCURRENCY`·`UWSGI_PROCESSES`·`UWSGI_WORKERS`, `GUNICORN_CMD_ARGS` 의 `-w`/`--workers`, 서버 실행 인자(`gunicorn`·`uvicorn`·`hypercorn`·`daphne`·`granian`·`uwsgi`, `python -m <서버>` 포함)의
`-w 4`·`-w4`·`--workers 4`·`--workers=4`·`--processes`, uwsgi 모듈의 `numproc`. 컨테이너·서버를 따로 여럿 띄우거나 외부 프로세스 관리자(systemd 인스턴스·쿠버네티스 복제)가 나누는 것은 알 수 없다 —
그래서 `DEBUG` 가 아니면 이 단서와 상관없이 거절한다. `DEBUG` 를 켠 채 외부에서 프로세스를 늘리는 것은 막지 못한다.

### 계약 시험

`tests/core/test_state_*_contract.py` 가 같은 묶음을 백엔드를 매개변수로 돌린다(db 는 PostgreSQL·MySQL 에서, redis 는 CI 의 Redis 컨테이너에서, memory 는 어디서나). 동시성은 실제 스레드와 실제 DB·Redis 에 `Barrier` 로 맞춘다.

| 영역 | 항목 |
|---|---|
| `RefreshTokenStore` | 재사용 감지 → 패밀리 폐기 · 다른 클라이언트의 refresh 거부(남의 재생은 유예 안에서도 재사용) · 만료 · 동시 회전 둘 중 하나만 성공 · 유예 재생은 같은 후속 토큰 · 유예 밖 재사용은 패밀리 폐기 · 폐기 조건(`revoke_matching`) · 스코프 줄이기(`narrow_family` 는 스코프만, 없는 패밀리는 만들지 않음) · 회전으로 첫 토큰의 수명을 넘겨 사는 패밀리도 `revoke_matching`·`client_pks_with_families` 가 찾는다 · 만료 뒤 쓴 토큰의 재사용은 패밀리 폐기 · `undo_rotation`(백엔드별 기대, 재생이 받아 간 후속·남의 회전·쓰인 후속은 되돌리지 않음) · 더 짧은 새 패밀리가 색인 TTL 을 줄이지 않음 |
| `DistributedLock` | 상호 배제 · 만료 뒤 새 주인 · 옛 핸들·남의 핸들 해제 불가 · 동시 잡기에 주인 하나 · `held` 대기 |
| `KitCache` | 값·삭제 · `add` · TTL · 고정 창 카운터(창이 밀리지 않는다) · 동시 증가에 손실 없음 · 동시 `add` 에 하나 |

db 회전의 행 잠금 범위는 PostgreSQL·MySQL 에서 실제 스레드로 회전과 사용자 비활성·클라이언트 정지를 겨뤄 교착이 없음을 본다(`test_state_refresh_locking.py`). 인가 벡터(`spec/vectors/auth/`)는 db 로 그대로 초록이다. 리프레시 흐름을 HTTP 입구에서 memory·redis 로 돌리는 시험(`test_state_refresh_http.py`)이 회전·재사용·유예·회수(RFC 7009)·비밀번호 변경·grant 회수와, 회전 뒤 응답 생성 실패·오류 응답(4xx)·커밋 실패를 주입해도 같은 토큰으로 다시 시도할 수 있음(db·memory·redis), 되돌림이 보안 기록을 남기고 토큰·해시를 담지 않음을 본다. 유예를 켠 db 에서 실제 스레드 둘이 겨뤄도 실패한 요청의 뒤처리가 다른 요청의 회전을 지우지 않음은 `test_state_refresh_locking.py` 가 본다.

## 시각

키트 코드는 `sandcorp_kit.core.clock.now()` 로 시각을 읽는다. `SANDCORP_KIT["CLOCK"]` 은 인자 없이 만드는 `Clock`
(`now() -> datetime`)의 경로(기본 `sandcorp_kit.core.clock.SystemClock`). 시험은 `use_clock(FixedClock(at))` 로 멈춘
시계를 끼우고 `advance(초)` 로만 움직인다.

모델의 시각 기본값(`AuditEvent.at`·`RoleAssignment.granted_at` 등)도 이 시계에서 온다. 경과 시간 재기만
`time.monotonic()` 을 쓴다.

## 식별자·난수

키트 코드는 식별자·토큰·비밀 난수를 `sandcorp_kit.core.ids` 에서 얻는다 — `new_ulid()`(앞 48비트는 키트 시계의
밀리초, 뒤 80비트는 난수), `token_bytes(n)`·`token_hex(n)`·`token_urlsafe(n)`(`secrets` 와 같은 모양).
`SANDCORP_KIT["IDS"]` 는 인자 없이 만드는 `Ids`(`token_bytes(n) -> bytes`)의 경로(기본
`sandcorp_kit.core.ids.SystemIds`, `secrets` 사용). 시험은 `use_ids(SeededIds(씨앗))` 로 정해진 바이트를 끼운다.

`sandcorp_kit/` 안에서 `timezone.now`·`datetime.now`·`time.time`·`time.localtime`·`time.gmtime`·`uuid4`·`secrets`·`random`·
`django.utils.crypto.get_random_string` 직접 사용은 ruff `TID251`(`django/pyproject.toml` 의 banned-api)이 막는다.
이름만으로 못 가르는 길 — 인자 없는 `timezone.localtime()`·`localdate()`, `import_module("secrets")`·`__import__`,
`getattr(x, "now")` 처럼 문자열로 꺼내기 — 는 `tools/check_clock.py`(AST, 시험 `test_check_clock.py` 가 키트 코드를 훑는다)가 막는다.
허용 자리는 `core/clock.py`·`core/ids.py` 뿐이다. 마이그레이션도 예외가 아니다 — 꼭 필요한 줄은 줄 단위 `noqa` 에 까닭을 단다.

## 전화번호

`sandcorp_kit.core.phone` — 번호를 다루는 함수는 이 파일 하나다. 규칙의 정본은 design.md M0.2 ⑥, 벡터 `vectors/core/phone.json`(값·거부 reason·엑셀 숫자 보정·`from_canonical`·`RawPhone.masked`), 호환 `vectors/core/compat/phone/sheets.json`.

| 이름 | 내용 |
|---|---|
| `parse(text)` | 바깥 입력 하나 → `PhoneNumber`. 틀리면 `InvalidPhone(Rejected)` `code=invalid_phone`, `reason` ∈ empty·chars·length·prefix·multiple·not_mobile(`extra.reason`) |
| `read(text)` | `parse` 또는 저장 표현(`from_canonical` — `+82…`·대표 번호 `tel:<숫자>;phone-context=+82`) 하나. 둘 다 아니면 `parse` 의 `InvalidPhone`(그 밖의 `tel:` URI 는 `chars`). 수신 거부 쓰기·대조가 쓴다(`test_read_takes_outside_syntax_or_stored_form`) |
| `PhoneNumber` | `canonical`(E.164, 국내 전용 대표 번호는 `tel:<숫자>;phone-context=+82`)·`kind`·`legacy`·`accept_kind`·`national()`·`formatted()`·`masked()`. `from_canonical(s)` 은 저장 표현만 |
| `RawPhone` | 파싱되지 않는 옛 저장 값. 원문과 `masked()`(뒤 4자리만) |
| `PhoneNumberField` | `CharField(max_length=40)` 에 `canonical`. 읽으면 `PhoneNumber`(옛 값 `RawPhone`), 검증·폼은 `parse`(저장 표현도 받음) → `ValidationError(code="invalid_phone")`, 조회는 `canonical` 비교(옛 값은 원문). 기본 `pii="phone"`(필드 속성) |
| `kit_core.W201` | 시스템 점검 경고 — `pii="phone"` 인데 `PhoneNumberField` 가 아닌 필드 |

### 입구

| 입구 | 성공 | 거부 |
|---|---|---|
| 엑셀 가져오기 `phone` 칸 | `compat/phone/sheets.json#import`·`phone.json#excel`, 데모 `test_student_import.py::test_phone_column_takes_one_number_and_rejects_the_rest` | 줄 오류 `invalid_phone` — 같은 벡터·`compat/errors/sheets-row.json#invalid_phone`·`sheets/import-files.json#row_errors_coordinates` |
| 엑셀 내보내기 `phone` 칸 | `compat/phone/sheets.json#export`, 데모 `test_booking_export.py::test_phone_column_is_formatted_and_old_values_stay_as_typed` | 거부하지 않는다 — 옛 값은 원문(`#old_text`·`#old_two_numbers`) |
| 모델·관리 입력(`PhoneNumberField`) | `test_core_phone_field.py::test_model_input_*`·`test_form_success_saves_canonical` | `test_model_validation_rejects_with_invalid_phone`·`test_form_rejects_with_invalid_phone`, 옛 값 `test_old_value_reads_as_raw_phone` |
| 알림 `notify.send` | `compat/notify-phone/send.json`#hyphen·#e164_then_hyphen·#legacy_mobile_opened, `test_notify_phone.py::test_reshaped_retry_finds_same_row`, 데모 `test_booking_class_reminder.py::test_reminder_retry_with_other_shape_keeps_one_row` | `compat/notify-phone/send.json`#two_numbers·#letters·#legacy_mobile·#representative, `test_channel_policy_rejects_before_write` |
| 알림 `queue_message` | `test_notify_phone.py::test_queue_message_entrance_parses_and_checks_policy` | 같은 시험(`010-000-0001`·`011-000-0001`) |
| 알림 발송·대체 발송 | `test_provider_gets_national`·`test_fallback_keeps_canonical` | `test_old_waiting_row_fails_invalid_phone_without_fallback`·`test_fallback_rechecks_new_channel_policy` |
| `recipient_for(user)` | 해당 없음 — 아직 없는 확장 지점 | 해당 없음 — 아직 없는 확장 지점 |
| 알림 email 채널 | `compat/notify-phone/send.json`#email·#email_twice(전화로 읽지 않는다) | 거부하지 않는다 |
| `OptOut` 쓰기 `notify.opt_out` | `test_notify_optout.py::test_opt_out_writes_canonical`·`test_opt_out_other_shape_returns_same_row`·`test_opt_out_keeps_email_as_typed`·`test_opt_out_keeps_legacy_mobile`, ORM `test_model_write_stores_canonical`·`test_get_or_create_with_typed_number_finds_canonical_row`·`test_bulk_create_and_bulk_update_store_canonical`·`test_queryset_update_stores_canonical`, 데모 `test_booking_ad_opt_out.py::test_parent_opt_out_by_phone_blocks_ads_in_every_shape` | `test_opt_out_rejects_bad_number_before_write`(`invalid_phone`, 행 0), 식 값 `test_queryset_update_refuses_expression_for_recipient`(`KitConfigError`) |
| `OptOut` 쓰기 — 관리 화면·수신 거부 처리 | 해당 없음 — 아직 없는 입구 | 해당 없음 — 아직 없는 입구 |
| `OptOut` 대조(광고 sms·lms·email·알림톡 대체 발송) | `compat/notify-optout/match.json`(18사례), `test_notify_optout.py::test_match_is_channel_free`·`test_unparsed_old_opt_out_still_matches_as_typed` | 거부하지 않는다 — 못 읽는 옛 거부는 원문 대조 |
| `OptOut` 병합 이전(`kit_notify.0004_optout_merge`, 비가역) | `test_merge_keeps_canonical_row_with_earliest_date`·`test_merge_without_canonical_row_keeps_earliest`·`test_merge_renames_single_row_and_keeps_unparsed_and_email`·`test_merge_stays_inside_each_tenant` | 되돌림 `IrreversibleError` — `test_merge_migration_is_irreversible` |
| 목록 필터 `filter[<전화>]`·`__in` | `test_notify_phone.py::test_list_filter_compares_canonical` | `test_list_filter_rejects_any_bad_value`(하나라도 못 읽으면 `invalid_filter`) |
| 마스킹 `pii="phone"`(K30) | 규칙 `phone.mask` — `test_notify_phone.py::test_mask_rule`, 적용은 `vectors/privacy/masking.json`(`test_vectors_privacy_masking.py`)·`example/tests/test_privacy_demo.py` | 거부하지 않는다 — 못 읽는 값은 끝 4자리만 |
| 전자서명 연락처(M10)·데모 실번호 검사(K33) | 해당 없음 — M10·K33 | 해당 없음 — M10·K33 |

## 리다이렉트 대상

`sandcorp_kit.core.redirect.safe_next(value, default="/")` — 바깥이 준 이동 대상(`next`·`redirect_to`·`return_to` 등)을 따르기 전에 거치는 곳은 이 함수 하나다. 벡터 `vectors/core/safe-next.json`.

- 같은 사이트의 상대 경로(`/` 로 시작, `//` 로 시작하지 않음)만 통과한다. 문자열이 아니거나 아래에 걸리면 `default`(입구가 정한다 — 이동하지 않는 입구는 `""`).
- 거부: 스킴·호스트가 있는 값(`http://…`·`javascript:`·`data:`), `//`·`/\` 로 시작하는 값, 백슬래시가 든 값(브라우저가 `\` 를 `/` 로 읽는다), 제어 문자(탭·개행은 브라우저가 지워 `/<탭>/host` 가 `//host` 가 된다), 앞뒤 공백. 마지막으로 Django `url_has_allowed_host_and_scheme(value, allowed_hosts=None)` 을 한 번 더 거친다.
- 키트 밖(브라우저) 쪽 짝은 `@sandcorp-kit/ui` 의 `sameOriginPath`(`ui/src/nav/redirect.ts`).

### 입구

| 입구 | 성공 | 거부 |
|---|---|---|
| `GET auth/social/<제공자>/start/?next=` | `test_auth_social.py::test_next_only_same_host`, `test_auth_social_oidc.py::test_next_relative_redirects_and_external_is_dropped` | `test_auth_social.py::test_next_refuses_open_redirect_samples`(세션에 `""`) |
| `GET auth/social/<제공자>/callback/` 의 302 | 같은 시험 | `test_auth_social.py::test_callback_rechecks_next_from_session`(세션 값을 바꿔도 JSON) |
| `social.start(next_url=)` 직접 호출 | `test_next_only_same_host` | 같은 시험 — 세션에 두기 전에 거른다 |
| `GET oauth/authorize` 의 `LOGIN_URL?next=` | 해당 없음 — 값을 바깥에서 받지 않고 `request.get_full_path()`(이 서버의 경로)를 Django `redirect_to_login` 으로 싣는다 | 해당 없음 |
| 아웃바운드 HTTP 3xx 따라가기 | 해당 없음 — 사용자 브라우저 이동이 아니라 서버 호출이며 `core.outbound` 가 홉마다 주소를 다시 검사한다 | 해당 없음 |

## 안전한 외부 HTTP

`sandcorp_kit.core.outbound` — 키트에서 바깥으로 나가는 HTTP 는 모두 전송기를 거친다. 규칙의 정본은 design.md §4 M0.2 ③, 주소 벡터 `vectors/core/outbound-addresses.json`, 옮긴 입구의 호환 벡터 `vectors/core/compat/outbound/`(`cimd.json`·`social.json`·`jwks.json`·`password-reset.json`).

| 이름 | 내용 |
|---|---|
| `public(limits)` | 바깥 입력 주소용 — https·443·허용 계열 주소만(`OUTBOUND.ALLOW` 를 보지 않는다 — 302 로 따라간 홉도), 자격증명·`bearer` 를 실을 수 없다. GET·HEAD 의 3xx 만 `limits.redirects` 만큼 따르며 홉마다 다시 검사, 그 뒤 3xx 는 그대로 |
| `configured(name, origins=, limits=, credentials=, bearer_to=)` | 배포 설정 출처용 — `origins` 정확한 출처 밖은 `origin`(비밀이 필요한 요청이면 먼저 `credentials`). 리다이렉트를 따르지 않는다. http·사설 주소는 허용 목록 출처만. 비밀 대상이 `origins` 밖이면 `KitConfigError` |
| `Header`·`FormField`·`Signer(fn)` | 비밀마다 `to=Target(origin, method, path)`(정확한 경로, 쿼리 제외) — 그 요청에만 머리·폼 칸·서명 머리를 넣는다. `Signer` 는 보낼 때마다 한 번 `fn(method, path, body)`. `repr` 에 값을 드러내지 않는다 |
| `fetch(url, method=, headers=, json=, form=, body=, bearer=)` | `bearer` 는 `bearer_to` 의 대상에만. 부른 쪽이 `Authorization`·`Cookie`·선언된 머리·폼 칸 이름을 직접 넣으면 `credentials`. 모든 요청에 `Accept-Encoding: identity` |
| `Reply` | `status`·`headers`(소문자)·`body`·`url`(마지막 홉)·`json()`(형식 오류는 `OutboundFailed(decode, possible)`) |
| `Limits` | `connect`·`total`(단조 마감 하나 — 해석·연결·TLS·쓰기·머리·본문)·`max_bytes`·`redirects`. `METADATA`(3·5·64KB·3)·`API`(3·30·1MB·0)·`LLM`(5·120·8MB·0)·`HEALTH`(3·3·64KB·0) |
| `OutboundRefused(Rejected)` | `code=outbound_refused`, `reason` ∈ scheme·host·userinfo·port·private_address·origin·credentials·redirect. 호출 전체에서 요청 바이트가 0 일 때만. 이름 해석 실패(EAI_AGAIN 등·빈 답)는 거부가 아니라 `OutboundFailed(resolve, none, dns)` — 거부는 해석 결과가 금지 대역일 때만 |
| `OutboundFailed(Transient)` | `code=outbound_failed`(503), `stage` ∈ resolve·connect·tls·send·headers·body·decode·redirect, `effect` ∈ none(resolve·connect·tls)·possible(그 뒤 전부), `reason`(timeout·dns·too_large·encoding·saturated·peer·…). 앞 홉이 바이트를 쓴 뒤 뒤 홉이 거부·실패하면 `stage=redirect, effect=possible` |
| `Network(resolver, connector, monotonic, pool)` | 이음매. 기본은 `system_resolver`·`SocketConnector`(검사한 IP 로 연결·`getpeername` 확인·SNI 는 원래 이름·연결마다 새로·환경 변수 프록시 안 따름) |
| `testing.FakeNetwork` | 이름별 주소(`answers()` 로 재결속, `add_host()` 는 없을 때만), (IP, 이름, 경로)별 응답 고정본(`fail` 단계·`seconds` 흘림·큰 본문·압축) 또는 요청을 받아 답하는 `route(url, handler)`, `calls`·`connections`·`resolved`·`headers_of(i)`, `network`·`public()`·`configured()` |

주소 판정: 표준 점 십진 IPv4·괄호 IPv6·IDNA 이름만(비표준 리터럴·zone id 는 `host`), 해석은 한 번이고 **모든** 주소가 허용 계열이어야 한다(IPv4 `is_global`·멀티캐스트·예약 아님, IPv6 `2000::/3` 안 `is_global` 이고 NAT64·6to4·Teredo·IPv4 호환 아님, IPv4 매핑은 풀어 판정). 연결은 첫 주소로 한 번.

정적 검사: ruff `TID251` 이 `urllib.request`·`http.client`·`httpx`·`requests`·`urllib3`·`socket.create_connection`·`socket.getaddrinfo`·`socket.socket` 을 막고 `core/outbound/wire.py` 만 예외. 문자열 import 는 `tools/check_clock.py` C002.

### 입구

| 입구 | 성공 | 거부 |
|---|---|---|
| CIMD 메타데이터 문서(`public` · `METADATA`) | `auth/cimd-fetch.json#accepts_public_document`·`#follows_public_redirect`, `compat/outbound/cimd.json#ipv4_mapped_public`, 데모 `test_mcp_demo.py::test_claude_connector_lists_bookings_over_mcp` | 사설 해석 → 연결 0: `auth/cimd-fetch.json#rejects_*`·`compat/outbound/cimd.json`, 데모 `test_mcp_demo.py::test_connector_whose_metadata_host_is_private_never_gets_fetched`. 응답 읽기 실패 → `invalid_client_metadata`(보안 기록 `timeout`·`too_large`·`encoding`): `#rejects_over_5_seconds`·`#rejects_body_over_64kb`·`compat/outbound/cimd.json#gzip_content_encoding` |
| 소셜 로그인 토큰·사용자 정보(제공자마다 `configured` `auth.social/<이름>` · `API` — 출처는 `token_url`·`userinfo_url`, `client_secret` 은 `FormField` 로 토큰 요청에만, 액세스 토큰은 `bearer_to` 의 사용자 정보 끝점에만) | `compat/outbound/social.json#kakao_ok`·`#naver_ok`·`#google_ok`, `test_auth_outbound.py::test_client_secret_only_on_token_request_bearer_only_on_userinfo`, 데모 `test_social_login.py::test_director_links_naver_and_signs_in_with_it` | 사설 해석 → 연결 0: `social.json#token_private_address`·`#userinfo_private_address`, `test_auth_outbound.py::test_userinfo_resolving_to_private_address_never_connects`, 데모 `test_social_login.py::test_kakao_profile_host_resolving_to_private_address_is_never_reached`. 다른 출처·다른 경로 사용자 정보에 bearer, 부른 쪽 `client_secret` → `credentials`: `test_auth_outbound.py::test_bearer_to_other_origin_userinfo_is_refused_before_any_byte`. 응답 읽기 실패 → `SocialLoginFailed`(`exchange`·`profile` 그대로): `social.json#token_too_large`·`#token_connect_fails`·`#token_gzip_content_encoding`·`#userinfo_connect_fails` 등 |
| 소셜 로그인 discovery | 해당 없음 — 지금 코드에 discovery 가 없다(제공자 주소는 프리셋). 생기는 티켓이 다음 홉을 `public` 으로 | 해당 없음 — 같은 까닭 |
| 자원 서버·구글 ID 토큰 JWKS(`jwks_uri` 가 issuer 와 같은 출처면 `configured` `auth.jwks/<출처>`, 다르면 `public` — 둘 다 `METADATA`, 자격증명 없음) | `compat/outbound/jwks.json#same_origin_ok`·`#other_origin_ok`·`#http_jwks_allowed`·`#private_address_allowed`, `test_auth_outbound.py::test_jwks_transmitter_same_origin_is_configured_other_is_public`, 데모 `test_federated_api.py` | 사설 해석 → 연결 0: `jwks.json#private_address`, http → `#http_jwks`. 응답 읽기 실패 → 옛 키 유지(없으면 `unknown_kid`): `#keeps_old_keys_on_failure`·`#too_large`·`#gzip_content_encoding`·`#connect_fails`, 구글 `social.json#google_jwks_down` |
| AI 제공자(제공자마다 `configured` `ai.provider/<이름>` · `LLM` — 출처는 `BASE_URL`, 키는 `Header` 로 그 출처·`POST`·끝점 경로에만 — anthropic `FEDERATION` 은 `Signer` 로 캐시의 액세스 토큰을, 교환 `ai.provider/anthropic/federation`·신원 `ai.provider/anthropic/identity` 전송기는 각 token URL 출처 하나, 둘 다 `OUTBOUND.ALLOW` 를 따름: `test_ai_federation.py::test_issuer_outside_the_allow_list_is_refused`·`::test_anthropic_token_url_outside_the_allow_list_is_refused`) | `compat/outbound/ai.json#anthropic_ok`·`#anthropic_allowed_private_base_url`, `test_ai_run.py::test_api_key_goes_only_to_its_endpoint` | 사설 해석 → 연결 0, 예약액 정산 뒤 다음 경로 한 번: `ai.json#anthropic_private_address`·`#openai_nat64_after_fallback`·`#anthropic_http_base_url`, `test_ai_run.py::test_private_address_makes_no_connection`. 요청 전 실패(`effect=none`) → 다음 경로 한 번: `#anthropic_connect_failure_falls_back`, `test_ai_run.py::test_connect_failure_falls_back_once`. 보낸 뒤 응답 잃음(`effect=possible`) → 대체 없음·예약액 정산·`error_code=provider_uncertain`·503(C10): `#anthropic_reply_lost`·`#anthropic_gzip_content_encoding`, 데모 `test_dashboard_ai.py::test_reply_lost_is_not_retried_elsewhere` |
| 알림 대행사(솔라피 — `configured` `notify.solapi` · `API`, 서명은 `Signer` 로 보내기 `POST`·상태 `GET` 끝점에만, 요청마다 한 번) | `compat/outbound/solapi.json#send_ok`·`#status_delivered`, `test_notify_solapi.py::test_solapi_signs_each_request_once_and_only_its_endpoints` | 사설 해석 → 연결 0, 설정 잘못(`KitConfigError` — 재시도·대체 없이 `failed`): `solapi.json#send_private_address`·`#send_6to4_address`·`#status_private_address`, `test_notify_solapi.py::test_solapi_private_address_makes_no_connection`. 보내기 응답 읽기 실패 → 다시 묻지 않고 `unknown`: `#send_reply_lost`·`#send_gzip_content_encoding`. 상태 조회 실패 → 메시지 상태 그대로(일시): `#status_reply_lost`·`#status_connect_failure`, `test_notify_solapi.py::test_status_lookup_failure_keeps_message_accepted` |
| 어댑터 health(`configured` `<자리>/<어댑터>/health` · `HEALTH` 3초, 키·서명은 health 끝점 `GET` 에만 — 「확장」 health) | 2xx `ok`·429 `degraded`: `test_core_ext_health.py::test_provider_health_reads_status_code_only`·`::test_health_key_goes_only_to_health_endpoint` | 사설 해석 → 연결 0·`down`: `::test_private_address_is_down_without_request`. 500 → `down` `HTTP 500`. 막힌 해석 → 기한 안에 `down`: `::test_blocked_dns_is_down_within_deadline`. 예외 → `down`(클래스 이름만) |
| 결제 PG | 해당 없음 — K26·K27 | 해당 없음 — K26·K27 |
| 바깥 웹훅 발송 | 해당 없음 — 생기는 티켓 | 해당 없음 — 생기는 티켓 |
| 관문 밖 — 비밀번호 재설정 메일 SMTP(요청 중 동기 `send_mail`, Outbox 행 없음 — 재시도·`unknown` 계약 없음) | `compat/outbound/password-reset.json#sent` | 메일 백엔드 연결 실패·시간 초과 → 지금 그대로 500(재설정 토큰 행은 남고 메일 0), 모르는 이메일은 202: `#smtp_connection_refused`·`#smtp_timeout`·`#unknown_email_with_smtp_down`. 호스트는 배포 설정 `EMAIL_HOST` 만. 시간 한도가 없으면 점검 `kit_notify.W001`, TLS(`EMAIL_USE_TLS`·`EMAIL_USE_SSL`, 6.1 `OPTIONS.use_tls`·`use_ssl`)가 꺼져 있으면 점검 경고 `kit_notify.W002`(아래 SMTP ① 과 같은 메일 백엔드) |
| 관문 밖 — notify smtp 채널 SMTP ①(Outbox 경유, Django SMTP 메일 백엔드) | `compat/outbound/smtp-channel.json#sent` | DATA 앞 끊김·시간 초과·4xx → 일시(재시도), 5xx·수신자 거절 → 영구: `smtp-channel.json#connect_*`·`#*_before_data`·`#recipients_550`·`#reply_*_after_data`. DATA 를 보낸 뒤 끊김·시간 초과 → 받았는지 몰라 `unknown`(다시 보내지 않음): `#disconnected_after_data`·`#timeout_after_data`. DATA 가 250 으로 접수된 뒤의 QUIT(연결 닫기) 실패는 결과에 쓰지 않는다 — 이미 받은 메일을 다시 보내지 않는다: `#timeout_at_quit_after_accepted`·`#disconnected_at_quit_after_accepted`. 메일 백엔드가 SMTP 인데 시간 한도(`EMAIL_TIMEOUT`, 6.1 `MAILERS` 의 `OPTIONS.timeout`)가 없으면 점검 경고 `kit_notify.W001`: `test_notify_email.py::test_smtp_without_timeout_is_warned` · TLS 가 꺼져 있으면 점검 경고 `kit_notify.W002`, 켜면 Django SMTP 백엔드가 인증서·이름을 검증(`ssl.create_default_context`): `test_notify_email.py::test_smtp_without_tls_is_warned`·`::test_smtp_tls_verifies_certificate` |
| 관문 자체(전송기) | `test_core_outbound.py`(비밀 주입 셋·대상 요청만·리다이렉트·재결속), 실소켓 `test_core_outbound_socket.py` | 거부 벡터 `outbound-addresses.json`, 교차 출처·`bearer`·부른 쪽 비밀 이름 → `credentials`, 둘째 홉 거부 → `redirect`/`possible`, 흘림·압축·크기·느린 해석·해석 풀 포화 |

## 오류 형식

```json
{"error": "<code>", "message": "<사람용>", "fields": {"<필드 또는 인자>": ["<code>"]}}
```

- `fields` 는 언제나 있다(없으면 `{}`).
- 오류마다 키를 더할 수 있다: 501 `feature_unavailable` 은 `module`(설치되지 않은 모듈 이름).
- `message` 는 사람용이다. 클라이언트는 `error` 코드로 판단한다.
- 401/403 은 authkit 표를 따른다(인증 티켓 K07·K08 이 더한다).

Django: `KitError`(`code`·`status`) 를 올리면 `TenantMiddleware` 가 이 형식으로 답하고 신호
`kit_error_answered(request, error)` 를 보낸다. `security = True` 인 오류는 감사 모듈이 보안 기록에 남긴다. 뷰가 직접 답할 때는 `error_response(code, message, status, fields=…)`.

### 갈래

키트 오류는 갈래 여섯 중 정확히 하나의 하위다. code·상태는 클래스가 정하고, 갈래는 워커·MCP 의 기본 처리만 정한다.

| 갈래 | 기본 code·상태 | 키트 클래스 |
|---|---|---|
| `Rejected` | `rejected` 400 | `UnknownSetting`·`InvalidArgs`(notify `Unencodable`·`TooLong` 포함)·`InvalidFilter`·`InvalidCursor`·`NoTenantContext`(auth `TenantRequired` 포함)·`CrossTenantReference`·`FeatureUnavailable`·`InvalidResetToken`·`AmbiguousCredentials`·`SocialLoginFailed`·`PromptVariableMissing`·`AiRefused`·`AiBudgetExceeded`·`FileTooLarge`·`TooManyRows`·`InvalidFile`·`ImportInvalid`·sheets `CellError`·`InvalidBinding` |
| `NotFound` | `not_found` 404 | `UnknownProvider` |
| `Conflict` | `conflict` 409 | `OpsNotMigrated`·`IllegalTransition`(전이표)·`ProposalConflict`·`CallNotQueued`·`MessageNotQueued`·`ImportState`·`AlreadyImported`·`RevalidationFailed`·`IdentityInUse`·`LastIdentity` |
| `NotPermitted` | `forbidden` 403 | `Unauthenticated`·`InvalidToken`·`InvalidCredentials`·`ReauthRequired`·`IdentityNotLinked`·`LoginLocked`·`InsufficientScope`·`TenantMismatch`(400)·`TenantForbidden`·`RoleProtected`·`SelfApproval`·`SessionRequired`·`RuleScopeExceedsOwner`·`AccountNotAllowed` |
| `NeedsHuman` | `needs_human` 500 | `AiNotConfigured`·`PromptMissing` |
| `Transient` | `unavailable` 503 | `AiUnavailable`·`RateLimited`(문의함 — `rate_limited` 429) |

`TenantError` 는 갈래가 아니라 테넌트 문맥 오류의 표지다(`NoTenantContext`·`CrossTenantReference`·`TenantMismatch`·`TenantForbidden` 이 함께 상속). `TenantMiddleware` 는 표지가 붙은 오류만 자체 거부로 답하고, 보안 기록 action 은 `tenant.resolve` 다.

설정 오류(`KitConfigError`·Django `ImproperlyConfigured`)는 갈래 밖이다. 키트 HTTP 응답 처리기는 500 `internal_error`(클래스 이름·메시지 없음)로 답하고, 원래 클래스·메시지는 운영 로그(`sandcorp_kit.ops`)와 운영 알림 신호 `kit_ops_alert(boundary, error)` 에만 남긴다. 운영 알림·보안 기록 신호(`kit_ops_alert`·`kit_worker_denied`)는 `send_robust` 로 보내고 받는 쪽 예외는 운영 로그에만 남긴다 — 워커는 Outbox·`JobRun` 행 상태를 먼저 확정한 뒤에 보내므로 받는 쪽 예외가 재시도·`running` 남김으로 번지지 않는다. 키트 관리 명령(`KitCommand`)은 키트 오류를 `<code>: <메시지>`, 설정 오류를 `설정 오류(<클래스>): <메시지>` 로 종료 코드 1 에 싣는다.

## 오류 코드

| 코드 | HTTP | 뜻 |
|---|---|---|
| `invalid_filter` | 400 | 목록 쿼리 인자가 허용 밖·읽을 수 없는 필드·틀린 값이다 |
| `invalid_args` | 400 | 요청 본문 인자가 틀렸다(`fields` 에 인자별 코드) |
| `unauthenticated` | 401 | 로그인·토큰이 없다 |
| `insufficient_scope` | 403 | 주체에게 그 동작의 스코프가 없다(보안 기록). 문장의 스코프 이름은 토큰 발급자 쪽 이름(auth.md 「보호 자원 메타데이터」 챌린지). MCP 도구 호출에서 역할만 막으면 HTTP 200 도구 오류이고 이름 없는 고정 문장이다(mcp.md 「스코프」) |
| `not_found` | 404 | 없는 행. 다른 테넌트의 행도 같다 |
| `feature_unavailable` | 501 | 선택 모듈이 없다(본문에 `module`) |
| `file_too_large` | 413 | 올린 파일·압축 해제 합계·항목 수가 한도를 넘었다(sheets) |
| `too_many_rows` | 413 | 시트의 행·열 수가 한도를 넘었다(sheets) |
| `invalid_file` | 400 | xlsx 가 아니거나 시트가 하나가 아니거나 필수 제목이 없다(sheets) |
| `import_state` | 409 | 확정할 수 없는 가져오기 상태(확정 중·확정됨·만료)(sheets) |
| `already_imported` | 409 | 같은 테넌트에서 같은 파일을 이미 확정했다(sheets) |
| `revalidation_failed` | 409 | 확정 때 다시 검증한 결과가 미리보기와 달라 all_or_nothing 확정을 거부했다(sheets) |
| `import_invalid` | 400 | 오류 줄이 있어 all_or_nothing 확정을 거부했다(sheets) |
| `upload_rejected` | 400 | 올리기 시작 인자가 purpose 정책 밖이다(`fields` 에 size·content_type·sha256·name·purpose·file)(storage) |
| `upload_mismatch` | 409 | 올린 바이트가 선언과 다르다 — `reason` ∈ missing·size·sha256·content_type·changed(storage) |
| `bad_signature` | 403 | 서명 주소가 맞지 않거나 만료됐다(보안 기록)(storage) |
| `payment_mismatch` | 409 | PG 응답·결제창 결과가 키트 결제와 맞지 않는다 — `reasons` 는 어긋난 칸 이름(쉼표)(payments) |
| `refund_not_allowed` | 409 | 환불할 수 없다 — `reason` ∈ state·exceeds·partial·idempotency(payments) |
| `order_not_payable` | 409 | 이 주문은 지금 결제를 시작할 수 없다(진행 중·결제됨)(payments) |
| `settlement_conflict` | 409 | 정산 기간을 이 상태·값으로 다룰 수 없다 — `reason` ∈ overlap·bounds·state(payments) |
| `settlement_period_closed` | 409 | 마감한 정산 기간의 정규 줄은 바꿀 수 없다 — 조정 줄로 더한다(payments) |
| `payment_rejected` | 400 | PG 가 요청을 확정적으로 거절했다 — `pg_code`(payments) |
| `payment_uncertain` | 500 | 요청이 나간 뒤 결과를 모른다 — 재조회로 확정한다(payments) |
| `render_failed` | 500 | PDF 를 만들지 못했다 — `reason` ∈ timeout·memory·crashed·render_error·output·font_fallback·file·unavailable. 문서는 번호를 가진 draft 로 남는다(documents) |
| `unknown_template` | 400 | 등록하지 않은 문서 템플릿 key·판이다(documents) |
| `document_conflict` | 409 | 문서를 이 상태·값으로 다룰 수 없다 — `reason` ∈ state·void·key·number·closed·expired·stale·locked·rate_limited·no_code·not_viewed·tampered(documents) |
| `ai_budget_exceeded` | 429 | AI 사용 한도(`ai.*` 호출에 걸린 규칙)를 넘어 호출하지 않았다. `UsageLimitExceeded` 의 하위 — `rule`·`window`·`ai_run`(실행 id), `Retry-After` 는 창 끝까지(ai) |
| `ai_refused` | 422 | 모델이 답을 거절했다(ai) |
| `ai_unavailable` | 503 | 용도 경로의 모든 모델이 실패했다(ai) |
| `ai_not_configured` | 500 | 용도 경로나 모델 단가가 설정에 없다(ai) |
| `prompt_missing` | 500 | 프롬프트 키의 활성 판도 기본 판도 없다(ai) |
| `prompt_variable_missing` | 400 | 프롬프트 변수 값이 없다. `fields` 에 변수 이름(ai) |
| `illegal_transition` | 409 | 전이표에 없는 전이 — 지금 상태에서 그 간선을 쓸 수 없다. `current`·`edge`(core) |
| `proposal_conflict` | 409 | 승인 큐 제안이 이미 결정됐거나 판이 바뀌었거나 만료됐다(ai) |
| `self_approval` | 403 | 자기 요청(요청자·규칙 owner 와 같은 user_id)은 결정할 수 없다(ai, 보안 기록) |
| `rule_scope_exceeds_owner` | 403 | 자동화 규칙 스코프가 owner(또는 권한을 넓히는 바꾸기에서 바꾸는 사람) 스코프보다 넓어 저장·바꾸기를 하지 않았다(ai, 보안 기록) |
| `message_not_queued` | 409 | 메시지가 이미 워커에 집혔거나 `queued` 가 아니라 취소·시각 바꾸기를 못 한다(notify) |
| `message_too_long` | 400 | LMS 가 2,000바이트(EUC-KR)를 넘는다. `extra.bytes`, `fields.body: ["message_too_long"]`(notify) |
| `unencodable_char` | 400 | EUC-KR 로 쓸 수 없는 글자. `extra.position`·`extra.char`, `fields.body: ["unencodable_char"]`(notify) |
| `call_not_queued` | 409 | 일회성 호출이 이미 워커에 집혀 취소·시각 바꾸기를 못 한다(jobs) |
| `session_required` | 403 | 키트 웹 세션의 사람만 하는 동작이다 — 승인 큐 결정, 사람 요청자, 규칙 auto 로 만들기·바꾸기(ai, 보안 기록) |
| `tenant_mismatch` | 400 | 테넌트 후보가 서로 다르다(보안 기록) |
| `tenant_required` | 400 | 다중 모드에서 문맥 없이 테넌트 행에 닿았다 |
| `cross_tenant_reference` | 400 | 다른 테넌트 행을 가리키거나 덮어쓰려 했다 |
| `tenant_forbidden` | 403 | 없는·정지된 테넌트, 또는 활성 멤버십 없음(보안 기록) |
| `role_protected` | 403 | 역할 보호 규칙 위반(보안 기록, spec/modules/perm.md 「보호 규칙」) |
| `invite_unusable` | 409 | 있는 초대 링크지만 쓸 수 없다 — `reason` ∈ expired·canceled·used·removed(spec/modules/perm.md 「초대 링크」) |
| `invalid_credentials` | 401 | 아이디·비밀번호·TOTP 가 틀렸다(어느 것인지 말하지 않는다, 보안 기록) |
| `reauth_required` | 401 | 최근 인증(10분)이 필요한 동작이다 |
| `login_locked` | 429 | 실패가 많아 로그인이 잠겼다(보안 기록) |
| `invalid_token` | 400 | 재설정 링크 토큰이 틀렸거나 지났거나 이미 쓰였다 |
| `invalid_token` | 401 | Bearer 액세스 토큰을 받지 않았다(RFC 6750, `WWW-Authenticate` 동봉, 보안 기록) — 같은 코드, 상태로 구분 |
| `ambiguous_credentials` | 400 | 한 요청에 세션 쿠키와 Bearer 가 함께 왔다(보안 기록) |
| `unknown_provider` | 404 | 설정에 없는 소셜 제공자 |
| `social_login_failed` | 400 | 소셜 로그인 콜백 거부 — `reason` 에 단계 이름(보안 기록) |
| `identity_not_linked` | 401 | 연결된 사용자가 없는 외부 신원(보안 기록) |
| `identity_in_use` | 409 | 다른 사용자에 연결된 외부 신원 |
| `last_identity` | 409 | 비밀번호 없는 사용자의 마지막 외부 신원은 끊지 못한다 |
| `invalid_cursor` | 400 | keyset `cursor` 가 위조·변조됐거나 다른 목록 쿼리의 것이다(「keyset cursor」) |
| `origin_forbidden` | 403 | MCP 끝점에 허용 목록 밖 `Origin` 이 왔다(보안 기록, spec/modules/mcp.md) |
| `invalid_binding` | 400 | 테넌트 바인딩 입력이 해석 경계(별칭·`DEMO_MODE`·`ALLOW_FAKE`·용량)를 지나지 못한다(core 확장) |
| `account_not_allowed` | 403 | 그 테넌트가 계정 `TENANTS` 밖이다(core 확장, 보안 기록) |
| `invalid_confirm_token` | 400 | MCP 쓰기 확인 토큰이 틀렸거나 지났거나 다른 호출의 것이다(까닭은 보안 기록에만) |

## 오류 계약표

정본은 이 표다. 계약의 단위는 클래스가 아니라 **(경계, code, 상태)** 다. 계약 대조 시험(`django/tests/core/test_core_error_contract.py`)이 키트 오류 클래스·직접 응답 자리·래퍼·동적 code 를 이 표와 대조하고, 행마다 벡터가 있는지 본다.

| 경계 | 뜻 |
|---|---|
| `http` | 키트 JSON 응답(「오류 형식」) |
| `oauth` | RFC 6749/6750 본문 `{"error", "error_description"}` — authlib(비표준) |
| `oauth-redirect` | authorize 오류의 302 `Location`(비표준) |
| `mcp-transport` | HTTP 상태 + JSON-RPC 오류, 빈 본문 405·413(비표준) |
| `mcp-tool` | `tools/call` 의 `isError` 결과 |
| `webhook` | 결과 웹훅 받기 응답 |
| `probe` | `/readyz` 503 본문 `{"status", "checks"}`(비표준) |
| `worker` | Outbox·`JobRun` 결과(code 없음 — `core/compat/errors/worker.json`) |
| `cli` | 관리 명령 종료 코드 1 |
| `sheets-row` | 가져오기 줄 오류 목록 |

### 계약 행

「낸 자리」는 클래스(`sandcorp_kit.` 뒤 경로), `직접: <파일>`(그 파일의 `error_response`·`JsonResponse`·`HttpResponse`), `래퍼: <모듈.함수>`, 또는 바깥 라이브러리 이름이다. code `-` 는 비표준 경계의 본문 없는·키트 형식 아닌 응답, `*` 는 「키트 오류 전부가 자기 code 로」다.

| 경계 | code | 상태 | 낸 자리 | 머리 | 보안·감사 | extra | 벡터 |
|---|---|---|---|---|---|---|---|
| http | `rejected` | 400 | `core.errors.Rejected` |  |  |  | `core/errors.json#rejected` |
| http | `conflict` | 409 | `core.errors.Conflict` |  |  |  | `core/errors.json#conflict` |
| http | `illegal_transition` | 409 | `core.transitions.IllegalTransition` |  |  | `current`·`edge` | `core/errors.json#illegaltransition` |
| http | `unknown_setting` | 400 | `core.ops.UnknownSetting` |  |  |  | `core/errors.json#unknownsetting` |
| http | `ops_not_migrated` | 409 | `core.ops.OpsNotMigrated` |  |  |  | `core/errors.json#opsnotmigrated` |
| http | `event_too_old` | 400 | `core.events.EventTooOld` |  |  |  | `core/errors.json#eventtooold` |
| http | `forbidden` | 403 | `core.errors.NotPermitted` |  | 감사 `denied` |  | `core/errors.json#notpermitted` |
| http | `needs_human` | 500 | `core.errors.NeedsHuman` |  |  |  | `core/errors.json#needshuman` |
| http | `unavailable` | 503 | `core.errors.Transient` | `Retry-After`(값이 있을 때) |  |  | `core/errors.json#transient` |
| http | `ai_not_configured` | 500 | `ai.budget.AiNotConfigured` |  |  |  | `core/compat/errors/http.json#ai_budget_AiNotConfigured` |
| http | `prompt_missing` | 500 | `ai.prompts.PromptMissing` |  |  |  | `core/compat/errors/http.json#ai_prompts_PromptMissing` |
| http | `prompt_variable_missing` | 400 | `ai.prompts.PromptVariableMissing` |  |  |  | `core/compat/errors/http.json#ai_prompts_PromptVariableMissing` |
| http | `proposal_conflict` | 409 | `ai.queue.ProposalConflict` |  |  |  | `core/compat/errors/http.json#ai_queue_ProposalConflict` |
| http | `self_approval` | 403 | `ai.queue.SelfApproval` |  | `security` |  | `core/compat/errors/http.json#ai_queue_SelfApproval` |
| http | `session_required` | 403 | `ai.queue.SessionRequired` |  | `security` |  | `core/compat/errors/http.json#ai_queue_SessionRequired` |
| http | `rule_scope_exceeds_owner` | 403 | `ai.rules.RuleScopeExceedsOwner` |  | `security` |  | `core/compat/errors/http.json#ai_rules_RuleScopeExceedsOwner` |
| http | `ai_budget_exceeded` | 429 | `ai.service.AiBudgetExceeded` | `Retry-After`(누적 창은 없음) |  | `rule`, `window`, `ai_run` | `core/compat/errors/http.json#ai_service_AiBudgetExceeded` |
| http | `ai_refused` | 422 | `ai.service.AiRefused` |  |  |  | `core/compat/errors/http.json#ai_service_AiRefused` |
| http | `ai_unavailable` | 503 | `ai.service.AiUnavailable` |  |  |  | `core/compat/errors/http.json#ai_service_AiUnavailable` |
| http | `ambiguous_credentials` | 400 | `auth.errors.AmbiguousCredentials` |  | `security` |  | `core/compat/errors/http.json#auth_errors_AmbiguousCredentials` |
| http | `identity_in_use` | 409 | `auth.errors.IdentityInUse` |  |  |  | `core/compat/errors/http.json#auth_errors_IdentityInUse` |
| http | `identity_not_linked` | 401 | `auth.errors.IdentityNotLinked` |  |  |  | `core/compat/errors/http.json#auth_errors_IdentityNotLinked` |
| http | `invalid_credentials` | 401 | `auth.errors.InvalidCredentials` |  |  |  | `core/compat/errors/http.json#auth_errors_InvalidCredentials` |
| http | `invalid_token` | 400 | `auth.errors.InvalidResetToken` |  |  |  | `core/compat/errors/http.json#auth_errors_InvalidResetToken` |
| http | `last_identity` | 409 | `auth.errors.LastIdentity` |  |  |  | `core/compat/errors/http.json#auth_errors_LastIdentity` |
| http | `login_locked` | 429 | `auth.errors.LoginLocked` |  |  |  | `core/compat/errors/http.json#auth_errors_LoginLocked` |
| http | `reauth_required` | 401 | `auth.errors.ReauthRequired` |  |  |  | `core/compat/errors/http.json#auth_errors_ReauthRequired` |
| http | `social_login_failed` | 400 | `auth.errors.SocialLoginFailed` |  |  |  | `core/compat/errors/http.json#auth_errors_SocialLoginFailed` |
| http | `unknown_provider` | 404 | `auth.errors.UnknownProvider` |  |  |  | `core/compat/errors/http.json#auth_errors_UnknownProvider` |
| http | `invalid_token` | 401 | `auth.resource.InvalidToken` | `WWW-Authenticate` |  |  | `core/compat/errors/http.json#auth_resource_InvalidToken` |
| http | `tenant_required` | 400 | `auth.server.TenantRequired` |  |  |  | `core/compat/errors/http.json#auth_server_TenantRequired` |
| http | `cross_tenant_reference` | 400 | `core.errors.CrossTenantReference` |  |  |  | `core/compat/errors/http.json#core_errors_CrossTenantReference` |
| http | `feature_unavailable` | 501 | `core.errors.FeatureUnavailable` |  |  | `module` | `core/compat/errors/http.json#core_errors_FeatureUnavailable` |
| http | `insufficient_scope` | 403 | `core.errors.InsufficientScope` |  | `security` |  | `core/compat/errors/http.json#core_errors_InsufficientScope` |
| http | `invalid_args` | 400 | `core.errors.InvalidArgs` |  |  |  | `core/compat/errors/http.json#core_errors_InvalidArgs` |
| http | `invalid_cursor` | 400 | `core.errors.InvalidCursor` |  |  |  | `core/compat/errors/http.json#core_errors_InvalidCursor` |
| http | `invalid_filter` | 400 | `core.errors.InvalidFilter` |  |  |  | `core/compat/errors/http.json#core_errors_InvalidFilter` |
| http | `tenant_required` | 400 | `core.errors.NoTenantContext` |  |  |  | `core/compat/errors/http.json#core_errors_NoTenantContext` |
| http | `not_found` | 404 | `core.errors.NotFound` |  |  |  | `core/compat/errors/http.json#core_errors_NotFound` |
| http | `tenant_forbidden` | 403 | `core.errors.TenantForbidden` |  | `security` |  | `core/compat/errors/http.json#core_errors_TenantForbidden` |
| http | `tenant_mismatch` | 400 | `core.errors.TenantMismatch` |  | `security` |  | `core/compat/errors/http.json#core_errors_TenantMismatch` |
| http | `unauthenticated` | 401 | `core.errors.Unauthenticated` |  |  |  | `core/compat/errors/http.json#core_errors_Unauthenticated` |
| http | `account_not_allowed` | 403 | `core.ext.errors.AccountNotAllowed` |  | `security` |  | `core/compat/errors/http.json#core_ext_errors_AccountNotAllowed` |
| http | `invalid_binding` | 400 | `core.ext.errors.InvalidBinding` |  |  |  | `core/compat/errors/http.json#core_ext_errors_InvalidBinding` |
| http | `invalid_phone` | 400 | `core.phone.InvalidPhone` |  |  |  | `core/compat/errors/http.json#core_phone_InvalidPhone` |
| http | `outbound_refused` | 400 | `core.outbound.errors.OutboundRefused` |  |  | `reason` | `core/compat/errors/http.json#core_outbound_errors_OutboundRefused` |
| http | `outbound_failed` | 503 | `core.outbound.errors.OutboundFailed` |  |  | `stage`·`effect`·`reason` | `core/compat/errors/http.json#core_outbound_errors_OutboundFailed` |
| http | `idempotency_conflict` | 409 | `inquiry.errors.IdempotencyConflict` |  |  |  | `core/compat/errors/http.json#inquiry_errors_IdempotencyConflict` |
| http | `rate_limited` | 429 | `inquiry.errors.RateLimited` | `Retry-After` |  |  | `core/compat/errors/http.json#inquiry_errors_RateLimited` |
| http | `call_not_queued` | 409 | `jobs.calls.CallNotQueued` |  |  |  | `core/compat/errors/http.json#jobs_calls_CallNotQueued` |
| http | `invalid_confirm_token` | 400 | `mcp.confirm.ConfirmRejected` |  |  |  | `core/compat/errors/http.json#mcp_confirm_ConfirmRejected` |
| http | `message_too_long` | 400 | `notify.length.TooLong` |  |  | `bytes` | `core/compat/errors/http.json#notify_length_TooLong` |
| http | `unencodable_char` | 400 | `notify.length.Unencodable` |  |  | `position`·`char` | `core/compat/errors/http.json#notify_length_Unencodable` |
| http | `message_not_queued` | 409 | `notify.service.MessageNotQueued` |  |  |  | `core/compat/errors/http.json#notify_service_MessageNotQueued` |
| http | `role_protected` | 403 | `perm.roles.RoleProtected` |  | `security` |  | `core/compat/errors/http.json#perm_roles_RoleProtected` |
| http | `invite_unusable` | 409 | `perm.invites.InviteUnusable` |  |  | `reason` | `core/compat/errors/http.json#perm_invites_InviteUnusable` |
| http | `already_imported` | 409 | `sheets.importing.AlreadyImported` |  |  |  | `core/compat/errors/http.json#sheets_importing_AlreadyImported` |
| http | `import_invalid` | 400 | `sheets.importing.ImportInvalid` |  |  |  | `core/compat/errors/http.json#sheets_importing_ImportInvalid` |
| http | `upload_rejected` | 400 | `storage.errors.UploadRejected` |  |  |  | `core/compat/errors/http.json#storage_errors_UploadRejected` |
| http | `upload_mismatch` | 409 | `storage.errors.UploadMismatch` |  |  | `reason` | `core/compat/errors/http.json#storage_errors_UploadMismatch` |
| http | `bad_signature` | 403 | `storage.signing.BadSignature` |  | `security` |  | `core/compat/errors/http.json#storage_signing_BadSignature` |
| http | `payment_mismatch` | 409 | `payments.errors.PaymentMismatch` |  |  | `reasons` | `core/compat/errors/http.json#payments_errors_PaymentMismatch` |
| http | `refund_not_allowed` | 409 | `payments.errors.RefundNotAllowed` |  |  | `reason` | `core/compat/errors/http.json#payments_errors_RefundNotAllowed` |
| http | `order_not_payable` | 409 | `payments.errors.OrderNotPayable` |  |  | `status` | `core/compat/errors/http.json#payments_errors_OrderNotPayable` |
| http | `settlement_conflict` | 409 | `payments.errors.SettlementConflict` |  |  | `reason` | `core/compat/errors/http.json#payments_errors_SettlementConflict` |
| http | `settlement_period_closed` | 409 | `payments.errors.PeriodClosed` |  |  |  | `core/compat/errors/http.json#payments_errors_PeriodClosed` |
| http | `payment_rejected` | 400 | `payments.errors.GatewayRejected` |  |  | `pg_code` | `core/compat/errors/http.json#payments_errors_GatewayRejected` |
| http | `payment_uncertain` | 500 | `payments.errors.Uncertain` |  |  |  | `core/compat/errors/http.json#payments_errors_Uncertain` |
| http | `render_failed` | 500 | `documents.errors.RenderFailed` |  |  | `reason` | `core/compat/errors/http.json#documents_errors_RenderFailed` |
| http | `unknown_template` | 400 | `documents.errors.UnknownTemplate` |  |  |  | `core/compat/errors/http.json#documents_errors_UnknownTemplate` |
| http | `document_conflict` | 409 | `documents.errors.DocumentConflict` |  |  | `reason` | `core/compat/errors/http.json#documents_errors_DocumentConflict` |
| http | `invalid_signature` | 401 | `payments.errors.WebhookRejected` |  | 보안 기록 `payments.webhook` |  | `core/compat/errors/http.json#payments_errors_WebhookRejected` |
| http | `import_state` | 409 | `sheets.importing.ImportState` |  |  |  | `core/compat/errors/http.json#sheets_importing_ImportState` |
| http | `revalidation_failed` | 409 | `sheets.importing.RevalidationFailed` |  |  |  | `core/compat/errors/http.json#sheets_importing_RevalidationFailed` |
| http | `file_too_large` | 413 | `sheets.reader.FileTooLarge` |  |  |  | `core/compat/errors/http.json#sheets_reader_FileTooLarge` |
| http | `invalid_file` | 400 | `sheets.reader.InvalidFile` |  |  |  | `core/compat/errors/http.json#sheets_reader_InvalidFile` |
| http | `too_many_rows` | 413 | `sheets.reader.TooManyRows` |  |  |  | `core/compat/errors/http.json#sheets_reader_TooManyRows` |
| http | `usage_limit_exceeded` | 429 | `usage.errors.UsageLimitExceeded` | `Retry-After`(누적 창은 없음) |  | `rule`, `window` | `core/compat/errors/http.json#usage_errors_UsageLimitExceeded` |
| http | `limit_key_missing` | 400 | `usage.errors.LimitKeyMissing` |  |  | `rule` | `core/compat/errors/http.json#usage_errors_LimitKeyMissing` |
| http | `usage_unavailable` | 503 | `usage.errors.UsageUnavailable` | `Retry-After: 1` |  |  | `core/compat/errors/http.json#usage_errors_UsageUnavailable` |
| http | `unknown_rule` | 400 | `usage.errors.UnknownRule` |  |  |  | `core/compat/errors/http.json#usage_errors_UnknownRule` |
| http | `usage_limit_conflict` | 409 | `usage.errors.LimitConflict` |  |  |  | `core/compat/errors/http.json#usage_errors_LimitConflict` |
| http | `internal_error` | 500 | `직접: core/errors.py` |  | 운영 로그·알림 `kit_ops_alert` |  | `core/config-errors.json#http_config_error` |
| webhook | `invalid_signature` | 401 | `core.errors.Unauthenticated` |  | 보안 기록 `notify.webhook` |  | `core/compat/errors/direct.json#webhook_bad_signature` |
| webhook | `not_found` | 404 | `core.errors.NotFound` |  |  |  | `core/compat/errors/direct.json#webhook_unknown_endpoint` |
| webhook | `invalid_args` | 400 | `core.errors.InvalidArgs` |  |  |  | `core/compat/errors/direct.json#webhook_body_not_array` |
| mcp-transport | `unauthenticated` | 401 | `직접: mcp/http.py` | `WWW-Authenticate`(`resource_metadata`) |  |  | `mcp/2025-11-25/transport.json#no_token_401` |
| mcp-transport | `invalid_token` | 401 | `직접: mcp/http.py` | `WWW-Authenticate`(`invalid_token`) | 보안 기록 `auth.token.rejected` |  | `mcp/2025-11-25/transport.json#token_for_other_resource_401` |
| mcp-transport | `origin_forbidden` | 403 | `직접: mcp/http.py` |  |  |  | `mcp/2025-11-25/transport.json#origin_not_allowed_403` |
| mcp-transport | `-` | 405 | `직접: mcp/http.py` | `Allow` |  |  | `mcp/2025-11-25/transport.json#get_405` |
| mcp-transport | `-` | 413 | `직접: mcp/http.py` |  |  |  | `mcp/2025-11-25/transport.json#body_over_1mb_413` |
| mcp-transport | `-` | 400 | `래퍼: mcp.http._json` |  |  |  | `mcp/2025-11-25/transport.json#parse_error_400` |
| mcp-transport | `insufficient_scope` | 403 | `래퍼: mcp.http._json` | `WWW-Authenticate`(`insufficient_scope`) |  |  | `mcp/2025-11-25/transport.json#call_out_of_scope_403` |
| mcp-tool | `*` | - | `키트 오류 전부(`tool_result`)` |  | 감사 `tool_error`·`denied` |  | `core/compat/errors/mcp-tool.json#kit_not_found` |
| mcp-tool | `internal_error` | - | `직접: mcp/protocol.py` |  | 감사 `tool_error` |  | `core/compat/errors/mcp-tool.json#bug` |
| probe | `-` | 503 | `직접: core/http.py` |  |  |  | `core/compat/errors/direct.json#readyz_worker_stale` |
| oauth | `invalid_request` | 400 | `authlib` |  |  |  | `auth/authorization.json#token_missing_verifier` |
| oauth | `invalid_client` | 400 | `authlib` |  |  |  | `auth/authorization.json#authorize_unknown_client` |
| oauth | `invalid_grant` | 400 | `authlib` |  |  |  | `auth/authorization.json#token_wrong_verifier` |
| oauth | `invalid_target` | 400 | `authlib` |  |  |  | `auth/authorization.json#token_resource_differs` |
| oauth-redirect | `invalid_request` | 400 | `authlib` |  |  |  | `auth/authorization.json#authorize_unknown_redirect_uri` |
| oauth-redirect | `invalid_request` | 302 | `authlib` | `Location`(`error`·`state`) |  |  | `auth/authorization.json#authorize_without_pkce` |
| oauth-redirect | `invalid_target` | 302 | `authlib` | `Location`(`error`·`state`) |  |  | `auth/authorization.json#authorize_without_resource` |
| oauth-redirect | `invalid_scope` | 302 | `authlib` | `Location`(`error`·`state`) |  |  | `auth/authorization.json#authorize_scope_outside_client` |
| sheets-row | `*` | 400 | `sheets.spec.CellError` |  |  |  | `core/compat/errors/sheets-row.json#required_empty` |
| cli | `*` | 1 | `core.errors.cli_exit` |  |  |  | `core/config-errors.json#cli_kit_error` |
| cli | `-` | 1 | `core.errors.cli_exit` |  | 운영 로그·알림 `kit_ops_alert` |  | `core/config-errors.json#cli_config_error` |

### 입구

키트가 오류를 바깥으로 내보내는 길마다 성공·거부 시험이 있다. 그 티켓에 없는 입구는 「해당 없음 — <티켓>」.

| 입구 | 경계 | 성공 | 거부 |
|---|---|---|---|
| 키트 뷰의 예외(`TenantMiddleware.process_exception` → `http_answer`) | `http` | `test_core_error_entrances.py::test_kit_view_success_passes_through` | `core/compat/errors/http.json`(클래스마다)·`core/errors.json`(갈래마다), 고객 뷰 `Http404` 는 Django 처리 `test_customer_django_404_is_left_to_django` |
| 키트 뷰의 설정 오류 | `http` | 위와 같음 | `core/config-errors.json#http_*` — 500 `internal_error`, 클래스 이름·메시지 없음, 운영 로그·알림 1 |
| `TenantMiddleware` 자체 거부 | `http` | `core/tenant-resolution.json`(200 사례) | `core/compat/errors/direct.json#middleware_*` — 보안 기록 `tenant.resolve` |
| 자원 서버 Bearer 거부 | `http` | `test_auth_resource.py::test_delegated_scopes_are_token_and_role` | `core/compat/errors/direct.json#bearer_malformed` — `WWW-Authenticate`·보안 기록 `auth.token.rejected` |
| OAuth 엔드포인트 | `oauth` | `auth/authorization.json`(토큰 발급 사례) | `auth/authorization.json#token_*` |
| OAuth authorize 리다이렉트 | `oauth-redirect` | `auth/authorization.json`(동의 뒤 코드 발급) | `auth/authorization.json#authorize_without_*`(302 `Location`)·`#authorize_unknown_redirect_uri`(본문 400) |
| 결과 웹훅 받기 | `webhook` | `core/compat/errors/direct.json#webhook_ok` | `core/compat/errors/direct.json#webhook_*` |
| 준비 검사 `readyz` | `probe` | `core/compat/errors/direct.json#readyz_ready` | `core/compat/errors/direct.json#readyz_worker_stale` |
| 엑셀 가져오기 줄 오류 | `sheets-row` | `sheets/import-files.json` | `core/compat/errors/sheets-row.json`·`sheets/import-cells.json` |
| 키트 관리 명령 | `cli` | `test_core_error_entrances.py::test_cli_success_passes_through` | `core/config-errors.json#cli_*` |
| MCP 도구 실행(`tools/call` handler) | `mcp-tool` | `test_mcp_tool_success_passes_through` | `compat/errors/mcp-tool.json`(갈래·설정 오류·그 밖 예외), `test_mcp_tool_conflict_is_tool_result`·`test_mcp_tool_config_error_alerts_and_hides` |
| MCP 전송·인자 파싱 | `mcp-transport` | `mcp/2025-11-25/transport.json` | `compat/errors/direct.json#mcp_bearer_malformed`·`#mcp_origin_forbidden`, 다른 자원용 토큰 `mcp/2025-11-25/transport.json#token_for_other_resource_401`(`invalid_token` 401) |
| Outbox 처리기 `send` | `worker` | `test_core_worker_entrances.py::test_outbox_success_done_without_side_effects`·`compat/errors/worker.json#outbox_send_ok` | `compat/errors/worker.json#outbox_send_*`(갈래·설정 오류·버그), `test_core_worker_entrances.py::test_outbox_*`(재시도 0·보안 기록·알림·콜백 예외), Message 는 `compat/notify-message/message.json` |
| `kit_jobs` 작업 본문 | `worker` | `test_core_worker_entrances.py::test_jobrun_success_ok`·`compat/errors/worker.json#jobrun_ok` | `compat/errors/worker.json#jobrun_*`, `test_core_worker_entrances.py::test_jobrun_*` |
| 구독 배달 | `worker` | `test_core_events.py::test_first_delivery_calls_subscriber_once_and_records` | 수신 기한 밖 `EventTooOld` → `dead`(`test_core_events.py::test_kit_event_deadline_uses_occurred_at_with_400_day_boundary`), `SubscriberSideEffect` → `dead` + 알림(`test_core_effects.py::test_effect_through_helper_in_subscriber_is_refused`) |
| 키트 ninja 라우터의 예외(`install(api)` → `as_kit_error`·`http_answer`) | `http` | `test_core_api.py::test_query_strings_are_not_strict_and_unset_response_keys_are_left_out` | `test_core_api.py::test_django_and_configuration_errors_use_the_error_format`·`::test_bad_bodies_are_400_error_not_422`·`::test_atomic_requests_still_roll_back_before_the_error_answer` |
| 기록 해석 `slot.resolve_recorded`·② `TENANTS` 밖(`core.slot.denied`) — 발송(첫·재시도) `failed`·`dead` + `config_failure` 알림, 조회(`lookup`·상태 조회)는 `unknown` + `config_failure` 알림, 계정 빈 옛 행은 `unknown` + 알림 | `worker`·`http` | `test_core_ext_bindings.py::test_retry_after_crash_keeps_the_pinned_account` | `test_core_ext_bindings.py::test_recorded_account_gone_is_unknown_and_fails_kit_check`·`::test_recorded_account_gone_on_lookup_alerts`·`::test_recorded_account_gone_on_status_lookup_alerts`·`::test_unpinned_old_row_is_not_resent_after_rebind`·`::test_http_resolve_outside_tenants_is_500`·`::test_worker_first_send_outside_tenants_fails_dead`·`::test_worker_retry_of_record_outside_tenants_fails_dead`·`::test_worker_lookup_of_record_outside_tenants_is_unknown`·`::test_status_lookup_of_record_outside_tenants_is_unknown` |
| 바인딩 저장 `bind()`·`assign()`(`invalid_binding` 400·`account_not_allowed` 403) | `cli`(관리 화면이 생기면 `http`) | `test_core_ext_bindings.py::test_kit_slots_bind_accounts_unbind`·`::test_kit_slots_unassigned_and_assign` | `core/compat/errors/http.json#core_ext_errors_*`, `test_core_ext_bindings.py::test_kit_slots_bind_refusals_exit_1`·`::test_bind_other_tenants_account_is_refused`·`::test_bind_bad_input_is_invalid_binding`·`::test_single_tenant_refuses_bind_and_kit_check_flags_rows`(단일 테넌트 bind → `SingleTenantBinding`, 종료 1) |

### 공유 허용

| code | 클래스 쌍 |
|---|---|
| `invalid_token` | `auth.errors.InvalidResetToken`(`http` 400, 본문만), `auth.resource.InvalidToken`(`http`·`mcp-transport` 401, `WWW-Authenticate`·보안 기록) |

그 밖에 code 하나를 두 클래스가 선언하면 시작 검사 오류 `kit_core.E101` 이다(하위 클래스가 물려받는 것은 선언이 아니다).

### 래퍼

상태를 인자로 받아 응답을 만드는 함수. 정의한 모듈 안에서만 부르고, 상태는 아래 집합의 리터럴이다.

| 래퍼 | 상태 |
|---|---|
| `mcp.http._json` | 200·400·403 |

### 동적 code

`Rejected(code=…)` 처럼 호출 자리에서 code 를 정하는 것. code 는 리터럴이고 이 표에 있어야 한다.

| code | 경계 | 자리 |
|---|---|---|
| `csrf_failed` | `http` | 문의 접수 `session_csrf` — 세션 쿠키가 실린 요청이 CSRF 검사를 못 지났다(`NotPermitted`, 403) — `test_inquiry_entrances.py` |
| `invalid_signature` | `webhook` | notify 결과 웹훅 `receive_solapi` — 서명이 없거나 틀리거나 낡았다(`Unauthenticated`, 401) — `test_notify_solapi.py` |
| `invalid_signature` | `webhook` | slack interactivity `signing.verify` — 서명이 틀렸다(`Unauthenticated`, 401) — `test_vectors_slack.py` |
| `signature_expired` | `webhook` | slack interactivity `signing.verify` — 요청 시각이 ±300초 밖이다(`Unauthenticated`, 401) — `test_vectors_slack.py` |
| `team_taken` | `http` | slack `store_installation` — 그 team 을 다른 테넌트가 연결 중이다(`Conflict`) — `test_slack_install.py`, 콜백은 `test_slack_oauth.py` |
| `already_connected` | `http` | slack `store_installation` — 이 테넌트에 다른 team 이 연결돼 있다(`Conflict`) — `test_slack_install.py` |
| `slack_user_required` | `http` | slack `install.start` — 설치는 테넌트의 사용자가 시작한다(`NotPermitted`, 403) — `test_slack_oauth.py` |
| `slack_tenant` | `http` | slack `service.disconnect` — 다른 테넌트에서 받은 주체다(`NotPermitted`, 403) — `test_slack_oauth.py` |
| `slack_not_connected` | `http` | slack `service.disconnect` — 끊을 연결된 설치가 없다(`NotFound`, 404) — `test_slack_oauth.py` |
| `slack_auth_invalid` | `http` | fake Slack `invalid_auth` — 봇 토큰이 무효다(`NotPermitted`) — `test_slack_install.py` |
| `slack_channel` | `http` | fake Slack `channel_not_found`·`not_in_channel`(`Rejected`) — `test_slack_install.py` |
| `slack_error` | `http` | fake Slack `message_not_found`·`user_not_found`(`Rejected`) — `test_slack_install.py` |
| `session_required` | `http` | mailbox `start_connect` — 세션 없이는 연결을 시작할 수 없다(`NotPermitted`, 403) — `test_mailbox_connect.py` |
| `mailbox_not_allowed` | `http` | mailbox `start_connect`·`start_reconnect`·`start_extend` — 지원하지 않는 공급자·허용하지 않는 요청(`Rejected`) — `test_mailbox_connect.py` |
| `mailbox_not_configured` | `http` | mailbox `start_connect`·`start_reconnect`·`start_extend` — 공급자 클라이언트 키 쌍이 없음(`Rejected`) — `test_mailbox_endpoints.py` |
| `mailbox_unavailable` | `http` | mailbox 공급자 호출 — 429·5xx·네트워크 끊김(`Transient`, `retry_after`) — `test_mailbox_errors.py` |
| `mailbox_bad_request` | `http` | mailbox 공급자 호출 — 429·5xx 가 아닌 거부, 새로 연 delta 의 410(`Rejected`) — `test_mailbox_errors.py` |
| `mailbox_disconnected` | `http` | mailbox 줄 사용 — 끊은 연결이다(`NotPermitted`, 403) — `test_mailbox_errors.py` |
| `mailbox_reconnect_needed` | `http` | mailbox 줄 사용 — 다시 연결해야 하는 줄이다(`NotPermitted`, 403) — `test_mailbox_errors.py` |
| `mailbox_send_unknown` | `http` | mailbox 보내기 — 요청을 보낸 뒤 끊겨 보냈는지 모른다(`NeedsHuman`) — `test_mailbox_errors.py` |
| `invalid_args` | `http` | mailbox 읽기·찾기 — 시각 인자에 시간대가 없다(`Rejected`, 400) — `test_mailbox_read.py` |
