# core — 테넌트·주체

설계: [`docs/design.md`](../../docs/design.md) M0. 벡터: [`vectors/core/`](../vectors/core/).
목록 규약·오류 형식 전체·Outbox·워커는 뒤 티켓(K03·K13)이 이 문서에 더한다.

## 설정

```python
SANDCORP_KIT = {
    "TENANCY": "single",          # single | multi. 다른 값은 시스템 점검 오류 kit_core.E003
    "TENANT_RESOLVERS": [...],    # 생략하면 token → header → subdomain
    "TENANT_DOMAIN": "academy.test",  # 서브도메인 해석의 바탕. 없으면 서브도메인 해석 끔
}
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

### Principal

모든 서비스 함수의 첫 인자. 바꿀 수 없는 값이다.

| 필드 | 형 | 규칙 |
|---|---|---|
| `iss` | 문자열 | 세션 주체는 `kit:session`, 토큰 주체는 발급자 |
| `sub` | 문자열 | 발급자 안의 주체 id. 세션 주체는 내부 사용자 id |
| `user_id` | 문자열 또는 null | 내부 사용자. **사람 동일성 판단은 `sub` 가 아니라 이것으로 한다** |
| `client_id` | 문자열 또는 null | OAuth 클라이언트 |
| `kind` | `user` · `client` · `ai` · `system` · `job` | |
| `via` | `web` · `api` · `mcp` · `ai` · `job` · `import` | |
| `tenant_id` | 문자열 또는 null | 문맥 테넌트 |
| `membership_id` | 정수 또는 null | 문맥 테넌트의 멤버십 |
| `scopes` | 문자열 집합 | 실효 스코프. perm 이 채운다 |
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
| `scoped_bulk_create(model, objs)` | `bulk_create` 대신. 테넌트가 비면 채우고, 다르면 거부, FK 대상 검사 |
| `raw()`·`extra()`·`RawSQL` | 금지 |

FK 대상 검사는 대상 행의 테넌트를 DB 에서 다시 읽어 비교한다(메모리의 객체를 믿지 않는다).

### 정적 검사 `tools/check_tenancy.py`

| 규칙 | 막는 것 |
|---|---|
| T001 | `raw()`·`extra()`·`RawSQL` |
| T002 | `_base_manager` 직접 사용 |
| T003 | `update(<FK>=…)`·`update(<FK>_id=…)`·`update(tenant=…)`·`update(**값)`·`bulk_update()`·`bulk_create()` |
| T004 | `.objects.get(pk=|id=)`·`get_object_or_404()` |

`tests` 폴더와 `test_*.py` 는 건너뛴다. 꼭 필요한 줄은 끝에 `# check_tenancy: allow — <까닭>`.

### 시스템 점검

| id | 내용 |
|---|---|
| `kit_core.E001` | `TenantScoped` 모델의 기본 매니저가 `TenantManager` 가 아니다 |
| `kit_core.E002` | base 매니저가 거른다(`Meta.base_manager_name`) |
| `kit_core.E003` | `TENANCY` 값이 `single`·`multi` 가 아니다 |

벡터: `vectors/core/tenant-isolation.json`.

## 오류 코드

| 코드 | HTTP | 뜻 |
|---|---|---|
| `tenant_mismatch` | 400 | 테넌트 후보가 서로 다르다 |
| `tenant_required` | 400 | 다중 모드에서 문맥 없이 테넌트 행에 닿았다 |
| `cross_tenant_reference` | 400 | 다른 테넌트 행을 가리키거나 덮어쓰려 했다 |
| `tenant_forbidden` | 403 | 없는·정지된 테넌트, 또는 활성 멤버십 없음 |

응답 본문은 `{"error": "<code>", "message": "<사람용>"}`.
