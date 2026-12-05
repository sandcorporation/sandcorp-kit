# usage — 사용량·한도

설계 근거는 `docs/design.md` M17. 오류 계약표는 [`core.md`](core.md) 「오류」, 이벤트는 [`events.md`](../events.md).

Django 앱 `sandcorp_kit.usage`(라벨 `kit_usage`). 호출 하나를 일 버킷에 쌓고(`record`), 한도 규칙의 카운터로 막는다(`@usage_limited`·`check`). 이 문서는 **지금 구현된 범위**를 적는다 — 분·월·누적 창, 주체·용도·모델·키 범위, 토큰·비용 측정값, soft 모드, 테넌트별 값, 예약·정산, HTTP 조회는 뒤 티켓에서 이 문서에 더해진다(M17 절 참고).

## 설정

```python
SANDCORP_KIT = {
    "USAGE": {
        "TZ": "Asia/Seoul",                       # 일 창·일 버킷 날짜의 시간대(기본값)
        "PRICES": {                               # USD / 100만 토큰, "<provider>:<model>" 또는 "<model>"
            "fake:demo-small": {"input": "3", "output": "15", "cached": "0.3"},
        },
        "RULES": [                                # 새 규칙 또는 같은 key 의 필드 덮어쓰기
            {"key": "chat.tenant.day", "limit": 50},
        ],
    },
}
```

- 모르는 `TZ` 는 `KitConfigError`. 설정은 호출마다 읽는다.
- 시스템 검사 `kit_usage.E001`: 규칙 선언 하나마다 — `key` 형식(`<영역>.<이름>…` 소문자)·겹침, `limit`(0 이상 정수), 모르는 칸, 이 판이 받는 값 밖의 `scope`·`measure`·`window`·`mode`·`entry`, `entry` 를 요청 수가 아닌 규칙에 씀, `call_types`·`models` 글롭 형식. 메시지에 규칙 `key`.

## 데이터 모델

둘 다 `TenantScoped`(기본 매니저가 테넌트로 거른다, 교차 테넌트 FK 없음).

### UsageBucket — 일 집계(보고용)

| 필드 | 뜻 |
|---|---|
| `date` | `USAGE["TZ"]` 달력의 날짜 |
| `subject` | `kind:id` 문자열, `""` 은 주체 없음(120자) |
| `call_type` | 용도(64자) |
| `model` | `provider:model`(제공자를 알 때) 또는 호출자가 준 이름(160자) |
| `requests`·`input_tokens`·`output_tokens`·`cached_tokens` | 합(BigInteger) |
| `cost_usd` | 합, `Decimal(18, 6)`. 단가를 모르는 호출은 더하지 않는다 |
| `unpriced_requests` | 단가를 몰라 비용을 더하지 못한 호출 수 |
| `source` | `record`(기본) |
| `complete` | 요청·토큰 열이 다 있는 행이면 참(기본) |

`(tenant, date, subject, call_type, model)` 유일(`kit_usage_bucket_key`).

### UsageCounter — 한도를 읽는 카운터

`(tenant, rule_key, scope_key, window_key)` 유일(`kit_usage_counter_key`). `scope_key` 는 범위의 값(`tenant` 범위는 `"-"`), `window_key` 는 창 키(일 창은 `YYYY-MM-DD`), `used`(BigInteger — 요청 수. 비용 규칙이 생기면 micro-USD 정수), `window_end`(창이 끝나는 순간, UTC). 행은 처음 쓸 때 만든다.

**카운터가 한도의 정본이고 버킷은 보고용이다** — 한도 판정은 카운터만 보고 버킷에서 카운터를 다시 만들지 않는다.

## 단가표

`USAGE["PRICES"]` — `{"<provider>:<model>": {"input", "output", "cached"}}`(USD / 100만 토큰, `cached` 없으면 `input`). 조회 `price(model, provider=None)`: `provider:model` → `model` 순서. **모르는 모델은 비용 0 이 아니라 `None`.** 호출 하나의 비용은

```
(input × p_input + output × p_output + cached × p_cached) / 10⁶   → 소수 6자리 올림
```

세 토큰 칸은 서로 겹치지 않는다. 벡터: `spec/vectors/usage/cost.json`.

## 창

이 판은 **일 창**만 받는다. 날짜는 `USAGE["TZ"]`(기본 `Asia/Seoul`) 달력이고, 창 키는 `YYYY-MM-DD`, 창 끝은 그 시간대의 다음 날 0시. 시각은 코어 `Clock` 만 쓴다. `Retry-After` = 창 끝까지 올림 초(최소 1). 벡터: `spec/vectors/usage/window.json`.

## 한도 규칙

규칙 = **(범위, 측정값, 창)** + 모드: `Rule(key, limit, scope="tenant", measure="requests", window="day", entry=None, mode="hard", call_types=None, models=None)`.

| 칸 | 이 판이 받는 값 |
|---|---|
| `scope` | `tenant` |
| `measure` | `requests` |
| `window` | `day` |
| `mode` | `hard`(넘으면 막음) |
| `entry` | `http` 또는 `call`(요청 수 규칙만, 생략하면 `call`) |
| `call_types`·`models` | 글롭(`fnmatch`, 생략하면 전부). `models` 는 `provider:model` 이름과 맞춘다 |

선언은 코드와 설정에서 온다. 코드는 앱의 `usage.py` 에서 `sandcorp_kit.usage.rules.declare(...)` 로 Registry `usage.rules` 에 등록(앱 적재 때 자동으로 읽는다. 같은 `key` 를 다른 값으로 또 선언하면 `RegistryConflict`), 설정은 `USAGE["RULES"]`. 겹친 `key` 는 **설정이 필드 단위로 이긴다**. 효과 규칙은 `key` 순서다. 한도 값은 호출마다 읽는다 — 읽기 순서의 자리는 `limit_of(rule)` 하나다(뒤 티켓이 테넌트 값을 앞에 더한다).

**한 규칙은 한 입구에서만 센다.** `entry=http` 규칙은 `@usage_limited` 만 올리고, `entry=call` 규칙은 `record`(올림)·`check`(읽기)만 건드린다.

## 카운터와 넘침 없음

`@usage_limited` 의 소비는 조건부 UPDATE 한 문장이다: `UPDATE counter SET used = used + 1 WHERE <키> AND used < :limit`. 영향 0행이면 행이 없거나 한도에 닿은 것이다 — 행이 있으면 초과, 없으면 세이브포인트 안 `INSERT`(유일 위반이면 있는 것으로 보고 넘어감) 뒤 한 번 더 한다. 행 잠금이 같은 카운터의 동시 소비를 한 줄로 세우므로 **동시 호출의 합이 한도를 넘을 수 없다**(PostgreSQL·MySQL 에서 경합 시험). 한 호출에 맞는 카운터가 여럿이면 한 `atomic` 안에서 규칙 `key` 순서로 올리고 하나라도 막히면 통째로 롤백한다(거절된 시도는 한도를 쓰지 않는다).

`record` 는 이미 일어난 호출이라 조건 없이 더한다(막지 못한다). `check` 는 읽기만 한다.

## 기록 `record`

```python
record(principal, *, call_type, model, provider=None, usage=Usage(input=0, output=0, cached=0),
       subject=None, at=None) -> Recorded(cost_usd: Decimal | None, unpriced: bool)
```

한 `atomic` 안에서 일 버킷에 더하고(`requests`+1, 토큰, 비용), `entry=call` 요청 수 규칙의 카운터를 조건 없이 올린다. **관측 전용 — 한도를 못 막는다.** 단가를 모르는 모델은 토큰·요청 수는 더하되 비용은 더하지 않고 `unpriced_requests` 를 올린다(`Recorded.cost_usd=None`). 같은 호출을 두 번 `record` 하면 두 번 더해진다. 바깥 `atomic` 이 롤백되면 함께 롤백된다. 입력 검사: `call_type`(1–64자)·`model`(비지 않음, `provider:` 붙인 이름 160자까지)·`subject`(120자까지)·토큰 0 이상·`at` 은 시간대가 있는 시각 — 어기면 `InvalidArgs`(`fields`), 아무것도 쓰지 않는다. `principal.tenant_id` 가 있는데 현재 테넌트와 다르면 `NotPermitted`.

`check(principal, *, call_type, model="", at=None)` — `entry=call` 요청 수 규칙을 읽기만 하고, 다음 한 건이 한도를 넘으면 `UsageLimitExceeded`.

### 더하기(원자)

읽고 더하고 쓰지 않는다. ① `UPDATE … SET n = n + :d WHERE <키>` — 영향 1행이면 끝. ② 0행이면 세이브포인트 안 `INSERT`. ③ 유일 제약 위반(동시에 다른 호출이 먼저 만듦)이면 세이브포인트만 롤백하고 ① 을 한 번 더 한다. `ON CONFLICT`·`ON DUPLICATE KEY` 에 기대지 않는다. **교착·잠금 시간 초과(PostgreSQL 40P01·40001·55P03, MySQL 1213·1205)는 모듈 안에서 다시 시도하지 않고 `Transient`(503)로 올린다** — 롤백된 트랜잭션의 재시작은 최상위 트랜잭션을 연 쪽의 일이다.

## 입구

한도가 걸리는 입구는 아래 표 하나다. 새 입구를 더하려면 표와 시험(`django/tests/usage/test_entrances.py`)에 먼저 더한다.

| 입구 | 걸리는 규칙 | 방식 | 초과 시 | 상태 |
|---|---|---|---|---|
| 뷰 데코레이터 `@usage_limited(call_type)` | `entry=http` 요청 수 | 위 조건부 UPDATE. 권한 검사(`require_scope`)보다 **안쪽**에 둔다(권한 없는 호출이 한도를 쓰지 않게). 동기 함수만 | `UsageLimitExceeded` — 감싼 함수는 부르지 않음 | 구현 |
| `usage.check` 직접 | `entry=call` 요청 수 | 읽기만(소비 없음) | `UsageLimitExceeded` | 구현 |
| `usage.record` 직접 | `entry=call` 요청 수 | 버킷 + 카운터 조건 없이 더함 | 막지 않음(관측 전용) | 구현 |
| HTTP 미들웨어 `UsageGuardMiddleware` | `entry=http` | — | — | 해당 없음 — U02 |
| 뷰 데코레이터의 `subject=`·`keys=`·MCP 도구 | `entry=http` | — | — | 해당 없음 — U02 |
| `usage.reserve` 직접 | 전부 | — | — | 해당 없음 — U04 |
| ai 호출 `ai.service.run` | 전부 | — | — | 해당 없음 — U05 |
| 값 쓰기 `set_limit` | — | — | — | 해당 없음 — U03 |
| 관리 명령·주기 작업 | — | — | — | 해당 없음 — U04·U07 |

## 오류

`UsageLimitExceeded(Rejected)` — `code="usage_limit_exceeded"`, HTTP 429, `headers()` 가 `Retry-After`(창이 끝날 때까지 올림 초, 최소 1). 같은 입력을 지금 다시 보내면 같은 결과(창이 끝나야 달라진다)라 `Rejected` 이고 워커는 재시도로 바꾸지 않는다. `extra` 는 `rule`·`window` 뿐이다 — 한도 값·사용량은 응답에 내지 않는다. 계약표 행·벡터: `core.md` 「오류」, `spec/vectors/core/compat/errors/http.json#usage_errors_UsageLimitExceeded`.

## 데모(예제 앱)

`POST /api/chat`(`@usage_limited("chat")`, 스코프 `booking.read`) — 규칙 `chat.tenant.day`(테넌트당 하루 20번, `entry=http`)가 센다. 답한 뒤 앱이 `usage.record`(fake 모델 `demo-small`)로 호출 하나를 일 버킷에 쌓는다. 규칙 선언은 예제 앱 `booking/usage.py`.

## 시험 기준

위치 `django/tests/usage/`. 벡터(`usage/cost`·`usage/window`), 기록·단가 없는 모델·막지 않음·입력 검사, 규칙 합치기·`kit_usage.E001`, 입구마다 성공·거부, 테넌트 격리, 마이그레이션 되돌림, 경합(PostgreSQL·MySQL 에서 `record` 20 동시 → 합 20, 한도 N 에 동시 M 호출 → 정확히 N 통과; SQLite 는 순차 시험만).
