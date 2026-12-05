# usage — 사용량·한도

설계 근거는 design.md M17. 오류 계약표는 [`core.md`](core.md) 「오류」, 이벤트는 [`events.md`](../events.md).

Django 앱 `sandcorp_kit.usage`(라벨 `kit_usage`). 호출 하나를 일 버킷에 쌓고(`record`), 한도 규칙의 카운터로 막는다(`@usage_limited`·`check`). 호출 앞에 상한을 잡고 뒤에 확정하는 예약·정산(`reserve`·`settle`)도 있다. ai 월 예산(`ai.monthly.cost`)을 이 모듈이 맡는다(「예약·정산·정리」·「ai 데이터 이전」). 비용은 USD 로 저장하고 원화는 표시 때만 곱한다.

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
        "DISPLAY_KRW_PER_USD": 1400,              # 선택 — 조회 응답의 표시용 원화 환산(저장·한도는 USD)
        "MIGRATE_KRW_PER_USD": 1400,              # 이전 때만 — 옛 ai 원화 데이터를 USD 로 옮기는 비율(아래 「ai 데이터 이전」)
        "REQUESTS_BACKEND": "db",                 # 분 창 요청 수 규칙의 길: "db"(기본) | "cache"
        "HTTP": {"ROUTES": [                      # UsageGuardMiddleware 의 경로 표
            {"prefix": "/api/chat", "call_type": "chat",
             "keys": {"visitor": "header:X-Visitor-Id", "ip": "ip"}},
        ]},
    },
}
```

- 모르는 `TZ` 는 `KitConfigError`. 설정은 호출마다 읽는다.
- 시스템 검사 `kit_usage.E001`: 규칙 선언 하나마다 — `key` 형식(`<영역>.<이름>…` 소문자)·겹침, `limit`(0 이상 정수), 모르는 칸, 이 판이 받는 값 밖의 `scope`·`measure`·`window`·`mode`·`entry`, `entry` 를 요청 수가 아닌 규칙에 씀, 분 창에 요청 수가 아닌 측정값, `key:` 범위에 `entry=http` 가 아님·`key:<이름>` 의 이름 형식, `model` 범위에 `entry=http`, `call_types`·`models` 글롭 형식. 메시지에 규칙 `key`.
- `kit_usage.E002`: `REQUESTS_BACKEND` 는 `db`·`cache` 중 하나. `cache` 는 상태 백엔드 `cache` 포트가 공유 백엔드(`redis`)일 때만 — 프로세스 안 `memory` 는 `DEBUG` 에서만 받는다.
- `kit_usage.E003`: `USAGE["HTTP"]["ROUTES"]` 항목 — `prefix`(`/` 로 시작)·`call_type`(비지 않은 문자열)·`keys`(`{이름: 출처}`, 출처는 `ip`·`user`·`header:<이름>`)·모르는 칸.
- `kit_usage.E005`: `PRICES` 의 `input`·`output`(·`cached`)는 모두 유한한 0 이상의 수 — 음수·NaN·무한대는 정산 뒤 `used` 를 거꾸로 돌린다(조회도 같은 검사로 `KitConfigError`).
- `kit_usage.E004`: `DISPLAY_KRW_PER_USD` 를 두었다면 0 보다 큰 유한한 수(숫자 또는 숫자 문자열). 두지 않으면 조회 응답에 `*_krw` 가 없다.

## 데이터 모델

모두 `TenantScoped`(기본 매니저가 테넌트로 거른다, 교차 테넌트 FK 없음). 앞 넷 외에 이전 상태 표 `UsageMigration`(아래 「ai 데이터 이전」)이 있다.

### UsageBucket — 일 집계(보고용)

| 필드 | 뜻 |
|---|---|
| `date` | `USAGE["TZ"]` 달력의 날짜 |
| `subject` | `kind:id` 문자열, `""` 은 주체 없음(120자) |
| `call_type` | 용도(64자) |
| `model` | `provider:model`(제공자를 알 때) 또는 호출자가 준 이름(160자) |
| `requests`·`input_tokens`·`output_tokens`·`cached_tokens` | 합(BigInteger) |
| `cost_usd` | 합, `Decimal(18, 6)`. 단가를 모르는 호출은 더하지 않는다 |
| `estimated_cost_usd` | 합, `Decimal(18, 6)`. 정산이 끝내 오지 않아 **예약액으로 확정한** 비용 — `cost_usd`(토큰 × 단가)와 따로 센다 |
| `unpriced_requests` | 단가를 몰라 비용을 더하지 못한 호출 수 |
| `source` | `record`(기본) |
| `complete` | 요청·토큰 열이 다 있는 행이면 참(기본) |

`(tenant, date, subject, call_type, model)` 유일(`kit_usage_bucket_key`).

### UsageCounter — 한도를 읽는 카운터

`(tenant, rule_key, scope_key, window_key)` 유일(`kit_usage_counter_key`). `scope_key` 는 범위의 값(아래 「범위」), `window_key` 는 창 키(아래 「창」), `used`(BigInteger — 측정값의 단위: 요청 수·토큰 수·마이크로달러 정수), `reserved`(BigInteger, 기본 0 — 열린 예약이 잡은 양. 한도 판정은 `used + reserved`), `window_end`(창이 끝나는 순간, UTC. 누적 창은 `NULL`), `warned_at`(soft 경보를 낸 순간 — `NULL` 이면 아직 안 냈다). 행은 처음 쓸 때 만든다.

### UsageReservation — 호출 앞에 잡은 상한

`status`(`open`·`settled`·`released`·`expired`, 기본 `open`)·`call_type`·`model`·`subject`·`amounts`(요청받은 원래 상한 `{"requests", "tokens", "cost_usd"(문자열)}`)·`bucket_date`(예약한 순간의 `USAGE["TZ"]` 날짜 — 정산·만료가 이 날짜 버킷에 쓴다)·`holds`(카운터마다 얼마를 잡았는지 `[{"rule", "scope", "window", "measure", "amount"}]` — 맞는 규칙이 없으면 비어도 행은 만든다)·`created_at`·`expires_at`·`closed_at`(닫은 순간, 열려 있으면 `NULL`). 인덱스 `kit_usage_resv_due`(`tenant`, `status`, `expires_at`). 전이표 벡터: `spec/vectors/usage/transitions.json`(`open → settled·released·expired`, 만료는 `expires_at <= 지금` 일 때만).

### UsageLimit — 테넌트별 값

`(tenant, rule_key)` 유일(`kit_usage_limit_key`). `limit`(BigInteger, 0 이상), `mode`(`hard`·`soft`), `enabled`(꺼진 규칙은 세지도 막지도 않는다), `version`(쓸 때마다 +1, 첫 값은 1), `updated_at`. 규칙의 모양(범위·측정값·창·입구·글롭)은 배포 선언이고 이 행은 **값**만 덮는다.

**카운터가 한도의 정본이고 버킷은 보고용이다** — 한도 판정은 카운터만 보고 버킷에서 카운터를 다시 만들지 않는다.

## 단가표

`USAGE["PRICES"]` — `{"<provider>:<model>": {"input", "output", "cached"}}`(USD / 100만 토큰, `cached` 없으면 `input`). 조회 `price(model, provider=None)`: `provider:model` → `model` 순서. **모르는 모델은 비용 0 이 아니라 `None`.** 호출 하나의 비용은

```
(input × p_input + output × p_output + cached × p_cached) / 10⁶   → 소수 6자리 올림
```

세 토큰 칸은 서로 겹치지 않는다. 벡터: `spec/vectors/usage/cost.json`.

## 창

`window` 는 `minute`·`day`·`month`·`total`. 모두 고정 창이고 시각은 코어 `Clock` 만 쓴다. `Retry-After` = 창 끝까지 올림 초(최소 1), **누적 창은 끝이 없어 `Retry-After` 를 내지 않는다**.

| 창 | 키 | 끝 | 쓰는 측정값 |
|---|---|---|---|
| `minute` | `m<에포크 분>` | 다음 분 0초 | 요청 수만(토큰·비용은 호출이 끝나야 안다) |
| `day` | `YYYY-MM-DD` | `USAGE["TZ"]` 의 다음 날 0시 | 전부 |
| `month` | `YYYY-MM` | `USAGE["TZ"]` 의 다음 달 1일 0시 | 전부 |
| `total` | `-` | 없음(`window_end` NULL) | 전부 |

날짜·달은 `USAGE["TZ"]`(기본 `Asia/Seoul`) 달력이다 — 서울 2/28 23:59:59 는 2월, 3/1 00:00:00 은 3월. 벡터: `spec/vectors/usage/window.json`(분·일·월·누적 경계, 서울 자정·달 경계·윤일 포함).

## 한도 규칙

규칙 = **(범위, 측정값, 창)** + 모드: `Rule(key, limit, scope="tenant", measure="requests", window="day", entry=None, mode="hard", call_types=None, models=None)`.

| 칸 | 이 판이 받는 값 |
|---|---|
| `scope` | `tenant`·`subject`·`call_type`·`model`·`key:<이름>`(아래 「범위」) |
| `measure` | `requests`(요청 수)·`tokens`(input + output + cached)·`cost_usd`(마이크로달러 정수 — 비용을 올림해 센다) |
| `window` | `minute`·`day`·`month`·`total` |
| `mode` | `hard`(넘으면 막음)·`soft`(막지 않고 센다 — 아래 「soft」) |
| `entry` | `http` 또는 `call`(요청 수 규칙만, 생략하면 `call`). 토큰·비용 규칙은 `record`·`reserve` 가 센다 |
| `call_types`·`models` | 글롭(`fnmatch`, 생략하면 전부). `models` 는 `provider:model` 이름과 맞춘다 |

선언은 코드와 설정에서 온다. 코드는 앱의 `usage.py` 에서 `sandcorp_kit.usage.rules.declare(...)` 로 Registry `usage.rules` 에 등록(앱 적재 때 자동으로 읽는다. 같은 `key` 를 다른 값으로 또 선언하면 `RegistryConflict`), 설정은 `USAGE["RULES"]`. 겹친 `key` 는 **설정이 필드 단위로 이긴다**. 효과 규칙은 `key` 순서다. 한도 값은 호출마다 읽는다 — 읽기 순서의 자리는 `limit_of(rule)` 하나다(뒤 티켓이 테넌트 값을 앞에 더한다).

**한 규칙은 한 입구에서만 센다.** `entry=http` 규칙은 `UsageGuardMiddleware`·`@usage_limited` 만 올리고, `entry=call` 규칙은 `record`(올림)·`check`(읽기)만 건드린다.

### 범위

한 규칙이 범위 값마다 따로 센다 — 카운터 행의 `scope_key` 가 그 값이다.

| `scope` | `scope_key` | 값의 출처 | 입구 |
|---|---|---|---|
| `tenant` | `-` | 현재 테넌트 | 모두 |
| `subject` | `kind:id`, 주체가 없으면 `-` | 호출의 주체(`Principal`) | 모두 |
| `call_type` | 호출의 `call_type` | `call_type` | 모두 |
| `model` | `provider:model` | `record`·`check` 의 모델 | `entry=call` 만 |
| `key:<이름>` | 그 키의 값(120자를 넘으면 `h:<해시>`) | 경로 표 `keys`·`@usage_limited(keys=)` | `entry=http` 만 |

`key:<이름>` 규칙의 키 값이 호출에 없으면(헤더 없음·빈 값) hard 규칙은 **닫힌 쪽**으로 — `LimitKeyMissing`(400 `limit_key_missing`, `extra.rule`)이고 **아무 카운터도 올리지 않는다**(키를 빠뜨려 한도를 피하지 못한다). soft 규칙은 건너뛰고 운영 로그만 남긴다. 키 값의 출처: `ip`(감사 모듈의 신뢰 프록시 규칙 `AUDIT["TRUSTED_PROXIES"]` 으로만 얻은 주소 — 날 `X-Forwarded-For` 를 읽지 않는다. 행에는 원문이 아니라 `ip:<해시>` 를 쓴다)·`user`(`kind:sub`)·`header:<이름>`. `call_types`·`models` 글롭은 이 범위와 별개로 **어떤 호출을 세는지** 를 좁힌다(`call_type` 범위에 `call_types` 가 없으면 모든 용도를 용도별로 센다).

### soft

`mode="soft"` 는 막지 않고 센다 — 카운터를 올릴 뿐 429 도 `check` 거절도 없다. 한도를 넘으면 경보를 **창마다 한 번** 낸다(Django 신호 `usage.signals.limit_warned` + 운영 로그; 받는 쪽 오류는 호출을 막지 않는다). DB 길은 카운터를 올린 뒤 `UPDATE counter SET warned_at = :now WHERE <키> AND warned_at IS NULL AND used > :limit` 가 1행일 때(같은 창의 동시 호출 중 하나만) 경보를 낸다 — 경보는 호출의 모든 카운터를 올린 **뒤**라 롤백된 호출은 경보도 남기지 않는다. 새 창은 새 행이라 다시 한 번 낸다. 신호 kwargs: `tenant_id`·`rule`·`scope_key`·`window`·`window_key`. 한 호출에서 hard 가 막으면 같은 호출의 soft 카운터도 함께 롤백된다.

## 테넌트별 값

규칙의 **값**(`limit`·`mode`·`enabled`)을 테넌트마다 바꾼다. 읽기 순서는 **테넌트 행(`UsageLimit`) → 설정 덮어쓰기(`USAGE["RULES"]`) → 코드 기본값**이고, 한도는 호출마다 읽어서 쓰므로 바꾸면 **다음 호출부터** 적용된다(다른 테넌트는 그대로). 읽기는 한 질의(테넌트 행 전부)다. 꺼진 규칙(`enabled=false`)은 카운터를 올리지도 막지도 않는다. 이미 센 카운터는 값을 바꿔도 그대로다 — 한도를 내리면 지금 센 값과 새 한도를 견준다.

```python
limits.set_limit(principal, rule_key, *, limit, mode=None, enabled=True, reason, version=None, entry=None) -> UsageLimit
limits.effective(rule_key) -> Applied(rule, enabled, source, version)   # source: "tenant" | "default"
```

쓸 수 있는 주체와 거부:

| 주체 | 결과 |
|---|---|
| 사람 — `kind=user`, `via` 가 `web`(세션)·`api`(OAuth), 스코프 `usage.manage` | 쓴다 |
| 같은 사람인데 `usage.manage` 가 없음 | 403 `insufficient_scope`(보안 기록) |
| `ai`·`mcp`·`job` 를 거친 주체, `client`, `system`(신뢰된 진입점 표지 없음) | `NotPermitted` — 스코프가 있어도 같다. 기계가 스스로 한도를 풀어 주지 못한다 |
| 관리 명령 `kit_usage limit set` 의 `system` 주체(`core.ops.trusted_entry("cli")` 표지, 이력 `via=cli`) | 쓴다 — 스코프를 보지 않는다 |
| 다른 테넌트 주체 | `NotPermitted` |

한 트랜잭션에서 규칙 행 잠금(`SELECT … FOR UPDATE`) → 값 쓰기 + `version + 1` → 감사 한 행(`audit.record_change`, action `usage.limit.changed`, `changes` = `limit`·`mode`·`enabled` 의 `[전, 후]`, `meta` = `rule`·`reason`·`via`·`version`, 행위자는 쓴 주체) → 신호 `usage.limit.changed`(`tenant_id`·`rule`·`before`·`after`·`version`·`by`). 감사가 실패하면 값도 롤백된다. **값이 그대로면 쓰지 않고 감사·신호도 없다.** 행이 아직 없으면 세이브포인트 안 `INSERT`(유일 위반이면 다른 호출이 먼저 만든 것 — 그 행을 잠그고 갱신 길로). `version` 을 주면 읽은 판과 다를 때 `LimitConflict`(행이 아직 없으면 0 이어야 한다). 입력: `limit`(0 이상 정수, `bool` 아님)·`mode`(생략하면 **잠근 행의 지금 값** — 잠그기 전에 읽은 값으로 남이 방금 바꾼 모드를 되돌리지 않는다. 행이 아직 없을 때만 규칙의 기본 모드)·`enabled`(`bool`)·`reason`(필수, 200자까지) — 틀리면 모아서 `InvalidArgs`, 모르는 규칙은 `UnknownRule`. 교착·잠금 시간 초과는 `Transient`(위 「더하기」와 같다).

## 스코프

`usage.read`(조회)·`usage.manage`(값 쓰기)·`usage.metrics`(`GET /kit/usage/metrics` — Prometheus 가 긁는 토큰). 요구하는 스코프이므로 역할·토큰에 넣어 줘야 한다 — 데모 `admin` 은 `usage.read`·`usage.manage`·`usage.metrics`.

## HTTP

`api.add_router("kit/usage/", router(<요청 → 주체>))`(`usage.http`, extra `ninja`). 모양은 `spec/openapi/usage.yaml`. 화면은 없다. 오류는 모두 `core.md` 「오류」 계약이다.

| 요청 | 스코프 | 뜻 |
|---|---|---|
| `GET /kit/usage/summary` | `usage.read` | 일 버킷 집계. 목록 규약(`ListSpec`)의 `filter[date__gte]`·`filter[call_type]`·`filter[model]`·`filter[subject]`·`filter[source]`(`__in`·`__lte` 포함)·`search`. `group_by`(쉼표, `date`·`call_type`·`model`·`subject`)가 없으면 합계 하나, 있으면 묶음마다 합. `group_by` 와 `sort` 는 같이 쓰지 못한다 |
| `GET /kit/usage/metrics` | `usage.metrics` | 버킷 합계(`call_type`·`model` 별 — 주체·날짜는 라벨이 아니다)를 Slot `usage.exporter` 의 `prometheus` 어댑터가 `kit_usage_requests_total{tenant,call_type,model}` 따위 노출 형식(`text/plain; version=0.0.4`)으로 렌더한다. 프로세스 안 카운터를 읽지 않아 여러 프로세스에서도 맞다. 바인딩이 없으면 404 |
| `GET /kit/usage/limits` | `usage.read` | `data`: 효과 규칙마다 `rule`·`scope`·`measure`·`window`·`entry`·`call_types`·`models`·`limit`·`mode`·`enabled`·`source`(`tenant`·`default`)·`version`(`default` 면 0). `counters`: 테넌트 범위 규칙의 지금 창 `rule`·`window`·`window_key`·`used`·`reserved`·`window_end` |
| `PUT /kit/usage/limits/{규칙 key}` | `usage.manage` | 본문 `{limit, mode?, enabled?, reason, version?}`(모르는 키 400). PUT 이라 `enabled` 를 생략하면 켠다. 응답 `{rule, limit, mode, enabled, version, updated_at}` |

집계 응답: `{"total": {...}, "groups": [{"key": {<group_by 칸>: 값}, ...}]}` — `total`·각 묶음은 `requests`·`input_tokens`·`output_tokens`·`cached_tokens`·`cost_usd`·`estimated_cost_usd`(Decimal 문자열)·`unpriced_requests`(단가를 몰라 비용을 못 더한 호출 수 — 0 원으로 감추지 않는다)·`incomplete`(합에 가져온 불완전 행(`complete=false`)이 들어 있으면 참)·`cost_krw`. `cost_krw` 는 설정 `DISPLAY_KRW_PER_USD` 가 있을 때만 — `cost_usd × 환율` 을 원 단위 반올림(0.5 올림)한 문자열이다. 표시용일 뿐 저장·한도·집계는 USD 다. 묶음은 `group_by` 순서로 정렬한다.

## 관리 명령

```
kit_usage limit set <규칙 key> --tenant <slug> --limit <값> [--mode hard|soft] [--disable] --reason <까닭>
kit_usage limit list --tenant <slug>
kit_usage expire [--tenant <slug>]
kit_usage prune [--tenant <slug>]
kit_usage prices-diff [--source litellm] [--tolerance 1%] [--check]
kit_usage recompute --from D --to D [--tenant <slug>] [--apply]
```

`expire`·`prune` 은 `--tenant` 를 빼면 모든 테넌트를 차례로 돌고 테넌트마다 한 줄(`<slug> expired=… skipped=… failed=… mismatches=…`·`<slug> pruned=…`)을 낸다 — 주기 작업(`usage.expire`·`usage.prune`)과 같은 일을 `kit_jobs` 없이 바깥 cron 으로 돌릴 때 쓴다.

`set` 은 `system` 주체(신뢰된 진입점)로 `set_limit` 을 부른다 — 감사 한 행(`via=cli`). `list` 는 효과 규칙·값·출처(`tenant`·`default`)·판을 한 줄씩 낸다. 없는 테넌트·규칙·값·까닭은 `CommandError`.

### 단가 대조 `prices-diff`

원천(Slot `usage.price_source` 의 `litellm`)의 표와 우리 `USAGE["PRICES"]` 를 **견주기만** 하고 표를 고치지 않는다. 줄은 셋이다: `missing <이름> remote=<입력/출력/캐시|unknown>`(최근 30일 버킷에 나온 모델인데 우리 표에 없음 — 모든 테넌트), `different <이름> ours=… remote=…`(양쪽에 있고 입력·출력·캐시 단가 중 하나가 허용 오차(기본 1%)를 넘게 다름), `ours_only <이름>`(우리 표에만 있음). 끝 줄 `missing=… different=… ours_only=…`. `--check` 면 하나라도 있을 때 종료 코드 1. 이름 맞춤은 `provider:model` → `model` 순서.

### 다시 계산 `recompute`

단가표를 고친 뒤 날짜 구간(`--from`·`--to`, 포함)의 일 버킷 `cost_usd`·`unpriced_requests` 를 **지금 단가표로** 다시 계산한다 — 버킷 합계 토큰으로 한 번 올림(호출별 올림의 합과 호출 수 × 10⁻⁶ USD 이내로 다르다), 단가를 모르면 `cost_usd=0`·`unpriced_requests=requests`. 기본은 dry-run(`<slug> scanned=… would_change=… skipped_import=… delta_usd=… dry-run`, 쓰기 0). `--apply` 는 버킷마다 `UPDATE … WHERE cost_usd·unpriced_requests·requests = :읽은 값` 으로 쓴다 — 읽은 뒤 `record` 가 더한 버킷은 덮지 않고 `changed_since_read` 로 보고한다(다시 돌리면 된다). `estimated_cost_usd`·토큰·요청 수와 **카운터는 그대로**다(버킷은 보고용 — 한도는 그때 센 값). `source="import"` 와 `complete=false`(토큰 열이 없던 행)는 건너뛰고 `skipped_import` 로 센다. 한도를 부르지 않는다.

## 내보내기·단가 원천 Slot

외부 효과만 Slot 이고 모두 fake 가 있다. 두 Slot 이 비어도(`required=False`, 암묵 fake — 운영에서 해석 거부) 모듈은 뜨고 빈 자리는 내보내지도 대조하지도 않는다. 어댑터 의존은 키트 전송기(`core.outbound` `configured`)뿐이라 extras `[usage]` 는 추가 패키지가 없다.

- `usage.price_source`(keyed, 키 `litellm`, 어댑터 `litellm`·`fake`): `fetch() -> dict[str, Price]`(USD / 100만 토큰). `litellm` 은 계정 옵션 `URL`(운영자가 넣는다 — 코드에 고정하지 않음)의 JSON 목록을 읽는다.
- `usage.exporter`(keyed, 키 `langfuse`·`prometheus`, 어댑터 `langfuse`·`prometheus`·`fake`, 능력 `push`·`pull`): `langfuse`(계정 옵션 `HOST`·`PUBLIC_KEY`·`SECRET_KEY`)는 push — `record`·`settle` 이 일 버킷을 쓴 **같은 트랜잭션**에 Outbox 행(topic `usage.export`, 멱등 키 `<키>:<사건 id>`)을 쓰고 워커가 `POST /api/public/ingestion` 으로 보낸다(바깥 실패는 행의 재시도로 흡수되고 기록·한도를 막지 않는다. 바깥 트랜잭션이 롤백되면 행도 없다). `prometheus` 는 pull — `GET /kit/usage/metrics`. 바인딩(설정·override)이 없는 키는 Outbox 행도 만들지 않는다.

## 이식 `usage.import_buckets`

`service.import_buckets(rows: Iterable[BucketRow], *, before: date | None = None) -> int` — 앱이 갖고 있던 옛 일 버킷 행을 데이터 마이그레이션이 옮겨 넣는 시스템 입구(지금 테넌트 문맥 안, 권한·한도 없음). **넣기만** 한다: 이미 있는 키(`date`·`subject`·`call_type`·`model`)가 하나라도 있으면 — 받은 행끼리 겹쳐도 — `Conflict` 로 통째로 취소하고 하나도 쓰지 않는다. 들어온 행은 `source="import"`, 요청 수·토큰 열을 모두 받았을 때만 `complete=true`(`BucketRow` 의 `None` 은 0 으로 넣고 거짓 — 토큰 0 은 「모름」). `before`(컷오버 날) 이후 날짜·음수는 `InvalidArgs`. **카운터는 건드리지 않고** `recompute` 는 수입 행을 건너뛴다.

## 카운터와 넘침 없음

`@usage_limited` 의 소비는 조건부 UPDATE 한 문장이다: `UPDATE counter SET used = used + 1 WHERE <키> AND used < :limit`. 영향 0행이면 행이 없거나 한도에 닿은 것이다 — 행이 있으면 초과, 없으면 세이브포인트 안 `INSERT`(유일 위반이면 있는 것으로 보고 넘어감) 뒤 한 번 더 한다. 행 잠금이 같은 카운터의 동시 소비를 한 줄로 세우므로 **동시 호출의 합이 한도를 넘을 수 없다**(PostgreSQL·MySQL 에서 경합 시험). 한 호출에 맞는 카운터가 여럿이면 한 `atomic` 안에서 `(규칙 key, scope_key)` 순서로 올리고(같은 순서라 교착이 줄어든다) 하나라도 막히면 통째로 롤백한다(거절된 시도는 한도를 쓰지 않는다). 동시 호출 시험(PostgreSQL·MySQL): 한도 7·5 두 카운터를 20 이 동시에 올리면 통과 정확히 5 건, 두 카운터 모두 5.

`record` 는 이미 일어난 호출이라 조건 없이 더한다(막지 못한다). `check` 는 읽기만 한다.

## 예약·정산·정리

호출 앞에 상한을 잡고(`reserve`), 끝나면 실제 값으로 확정하거나(`settle`) 아무것도 쓰지 않았으면 돌려준다(`release`). 정산이 안 오면 시한 뒤 `expire` 가 예약액으로 확정한다. 모두 `sandcorp_kit.usage.service` 에서 부른다.

```python
reserve(principal, *, call_type, model, amounts=Amounts(requests=1, tokens=0, cost_usd=0),
        subject=None, ttl=15분, at=None) -> Reservation(id, tenant_id, amounts, expires_at)
settle(reservation, usage, *, charge_reserved=False) -> bool
release(reservation) -> bool
expire(*, limit=500) -> ExpireReport(expired, skipped, failed, mismatches)
reconcile() -> list[Mismatch]
prune(*, at=None) -> int
```

**`reserve`** — `amounts` 는 호출이 넘을 수 없는 **상한**(요청 수·토큰 수·최대 비용 USD)이다. 맞는 규칙(`entry=call`, `call_types`·`models` 글롭)마다 한 `atomic` 안에서 `(규칙 key, scope_key)` 순서로 카운터에 조건부 UPDATE 한 문장 `UPDATE counter SET reserved = reserved + :a WHERE <키> AND used + reserved + :a <= :limit` 를 건다. 행 잠금이 같은 카운터의 동시 예약을 한 줄로 세우므로 **합이 한도를 넘을 수 없다**. 하나라도 0행이면(행이 아직 없으면 세이브포인트 안 `INSERT` 뒤 한 번 더) `UsageLimitExceeded` 이고 앞서 올린 것은 모두 롤백된다(거절된 시도는 한도를 쓰지 않는다). soft 규칙은 막지 않고 올리며, 올린 뒤 `used + reserved` 가 한도를 처음 넘기면 경보를 낸다. 맞는 규칙이 하나도 없어도 예약 행(`holds=[]`)은 만든다 — 만료 때 버킷에 쌓을 귀속이 필요해서다. 올릴 양이 0 인 맞는 규칙(예: 토큰 상한을 모르고 `tokens=0` 으로 잡음)도 규칙·창 귀속을 `holds` 에 남기고 카운터 행만 보장한다(넘침 검사 없음) — 그래야 정산의 실제 값이 그 카운터 `used` 에 든다.

- 비용(`cost_usd`) **hard** 규칙이 걸리는 호출의 모델에 단가가 없으면 상한을 알 수 없어 `UnpricedModel`(설정 오류, `KitConfigError` 하위)이고 카운터는 그대로다 — 한도 없이 통과시키지 않는다.
- 호출 앞 예약은 자기 트랜잭션으로 커밋해야 호출이 나간 뒤 바깥이 롤백돼도 남는다 — **바깥 `transaction.atomic` 안에서 부르면 `KitConfigError`**(시험 설정 `TESTING` 은 제외). `settle`·`release` 는 바깥 안에서 불러도 된다.
- 교착·잠금 시간 초과(PostgreSQL 40P01·40001·55P03, MySQL 1213·1205)는 모듈 안에서 다시 하지 않고 `Transient`(503)로 올린다. 다시 하는 것은 부른 쪽의 일이다.
- 입력 검사: `amounts` 0 이상(비용은 유한한 수)·`ttl` 0 보다 김·`call_type`·`model`·`subject` 길이·`at` 은 시간대가 있는 시각 — 어기면 `InvalidArgs`. 다른 테넌트의 주체는 `NotPermitted`.

**`settle`** — 한 `atomic` 안에서 먼저 예약 행을 `open → settled` 로 조건부 전이한 **뒤**에 카운터를 쓴다: `holds` 마다 `reserved -= 잡은 양`, `used += 실제 값`(조건 없음 — 이미 일어난 일), 일 버킷에 요청 수·토큰·비용(`record` 와 같은 계산). 실제 값은 `requests` 는 `amounts.requests`, `tokens` 는 `usage` 의 합, `cost_usd` 는 단가로 올림한 마이크로달러(단가를 모르면 잡은 양)다. 이미 끝난 예약(두 번째 정산·해제·만료가 먼저)이면 아무것도 바꾸지 않고 `False`. `charge_reserved=True` 는 응답을 잃어 실제 값을 모를 때 예약액으로 확정한다 — 카운터는 `holds` 만큼, 버킷은 `amounts`·`bucket_date` 대로 요청 수와 **`estimated_cost_usd`** 를 올린다(토큰은 상한 추정이라 버킷 토큰에 더하지 않고 `cost_usd` 도 건드리지 않는다).

**`release`** — 요청이 나가지 않았다. `open → released` 로 전이한 뒤 `holds` 만큼 `reserved` 를 돌려주고 버킷에는 쓰지 않는다. 끝난 예약이면 `False`.

**`expire`** — 문맥 테넌트에서 `expires_at` 이 지난 열린 예약(한 번에 최대 `limit`)을 **예약 하나씩 한 트랜잭션**으로 예약액 확정한다: `open → expired`(조건 `expires_at <= 지금`)로 먼저 전이하고, `reserved -= 잡은 양`·`used += 잡은 양`, 버킷에 요청 수와 `estimated_cost_usd`, 동기 신호 `usage.reservation.expired`, 운영 로그. 한도는 검사하지 않는다(이미 일어났을 수 있는 호출이다). 교착은 그 예약만 미루고(`skipped`) 다음 회차가 다시 한다. 신호를 받는 쪽의 오류는 그 예약의 확정을 롤백하고 `failed` 로 센다. 끝에 `reconcile` 로 카운터와 열린 예약을 대조한다.

**`reconcile`** — 카운터의 `reserved` 와 열린 예약 `holds` 의 합이 다른 카운터를 `Mismatch(rule, scope, window, counter, reservations)` 로 돌려준다. 두 번 읽어도 같은 것만 어긋남으로 본다(그사이 오간 예약을 거르려고). 운영 알림만 내고 **자동으로 고치지 않는다**.

**`prune`** — 창이 끝난 지 2일 넘은 카운터 중 열린 예약이 없는(`reserved = 0`) 행을 지운다. 누적 창(끝 없음)과 일 버킷은 지우지 않는다. 닫힌 예약 행은 지우지 않는다.

주기 작업(`kit_jobs` 가 있으면 앱 적재 때 자동 등록, 테넌트별): `usage.expire`(5분마다, 놓친 회차는 건너뜀)·`usage.prune`(하루 한 번, 놓치면 한 번 따라잡음). 관리 명령 `kit_usage expire`·`prune` 이 같은 일을 한다.

**경합 규칙** — 같은 예약을 `settle`·`release`·`expire` 가 동시에 닫으려 해도 예약 행의 조건부 전이를 이긴 한 쪽만 카운터를 쓴다(진 쪽은 `False`·0행이고 아무것도 바뀌지 않는다). 만료가 먼저면 늦은 정산은 `False`, 정산이 먼저면 `expire` 는 그 예약을 건너뛴다(`expired` 에 세지 않는다).

## ai 데이터 이전

옛 `kit_ai` 가 원화(KRW)로 센 월 예산·실행 비용을 USD 로 옮긴다 — `kit_ai.0007_usage_from_ai`(앞 방향·되돌림)와 `kit_ai.0008_drop_krw`(옛 칸·표 제거 + 가드). 두 마이그레이션은 **데이터 이전**이라 새 파일이고 둘 다 `kit_ai` 앱에 있다 — `kit_usage` 의 마이그레이션은 `kit_ai` 에 기대지 않는다(의존이 `INSTALLED_APPS` 에 따라 바뀌면 `kit_usage` 만 깐 DB 에 나중에 `kit_ai` 를 더할 때 `InconsistentMigrationHistory` 가 난다). `kit_ai` 가 없는 설치에는 이전이 없다.

**순서**(`migrate` 한 번): `kit_usage.0001`(표 다섯 — `UsageMigration` 포함) → `kit_ai.0006_usage_link`(`AiRun.cost_usd`·`usage_reservation` 더하기, 옛 칸·표는 그대로) → `kit_ai.0007_usage_from_ai`(데이터) → `kit_ai.0008_drop_krw`(가드 + `cost_krw`·`reserved_krw` 제거 + `AiBudget` 삭제). `cost_usd` 는 `NOT NULL default 0`(`db_default`)이라 「아직 안 옮긴 행」은 `cost_krw > 0 AND cost_usd = 0` 이다.

**`UsageMigration`** — 테넌트마다 한 행 `(tenant, name="from_ai")` 유일: `status`(`copying`·`done`·`aborted`), `ratio`(원/달러, 소수 6자리 — 이전을 시작할 때 정한 값 하나), `fingerprint`(시작 때 잰 옛 쓰기 지문: 테넌트의 `AiRun` 행 수·원화가 0 이 아닌 행 수·`cost_krw` 합·`reserved_krw` 합·`AiBudget` 행 수·`spent` 합·`reserved` 합), `reason`, `updated_at`. 옮길 행(`AiBudget`, 또는 `cost_krw`·`reserved_krw` 가 0 이 아닌 `AiRun`)이 있으면 `AiRun`·`AiBudget` 행이 있는 모든 테넌트에 만든다.

**멈춘 배포 전용.** 배포 순서: ① 옛 코드의 쓰기를 멈춘다(ai 호출·옛 `ai.settle_stale` 워커 포함) ② 옛 pending `AiRun` 이 정산될 때까지(또는 옛 만료로) 배출한다 ③ 쓰기 정지를 유지한 채 DB 덤프를 뜬다 ④ `USAGE["MIGRATE_KRW_PER_USD"]` 를 정하고 `migrate` ⑤ 새 코드를 띄운다. 옛·새 코드가 같은 DB 에 동시에 쓰는 롤링 이전은 지원하지 않는다(가드가 흔적으로 잡는다).

**환산 비율의 출처.** `USAGE["MIGRATE_KRW_PER_USD"]`(100 이상인 수, 소수 6자리까지 — 100 밑이면 이전을 시작하기 전에 `KitConfigError`)가 먼저, 없으면 설정에 **명시된** `AI["KRW_PER_USD"]` 다(코드 기본값은 쓰지 않는다 — 단 옛 키가 남아 있으면 점검 `kit_ai.E301` 이 `migrate` 를 막으므로 실제로는 `MIGRATE_KRW_PER_USD` 로 옮긴다). 표시용 `DISPLAY_KRW_PER_USD` 와 별개다. 정한 비율은 상태 행에 저장하고 재개·되돌림은 **저장된 비율만** 쓴다 — 설정에 비율이 있는데 저장된 것과 다르면 멈춘다(설정을 되돌려 재개하거나 이전을 되돌린 뒤 새 비율로 다시). 설정이 없으면 저장된 값을 쓴다. 상태 행이 없는 되돌림(새 설치에서 쌓인 USD 값을 원화로 되돌림)은 설정 비율이 필요하고 없으면 멈춘다. 올림은 USD 소수 6자리.

**앞 방향.**
1. 시작 가드 — 쓰기 전에 전부 확인하고 하나라도 걸리면 `RuntimeError`, 아무 표도 안 바뀐다: 상태가 `aborted` 인 행이 있음 · 옮길 행이 있는데 비율이 없거나 0 이하·숫자 아님(「옛 ai 데이터 N행을 옮기려면 `USAGE["MIGRATE_KRW_PER_USD"]` 가 필요하다」 — 옮길 행이 없으면 비율 없이 지나간다) · 옛 pending 예약(`status=pending AND settled_at IS NULL` 인 `AiRun`, `reserved ≠ 0` 인 `AiBudget`) · 상태 행 없는 테넌트에 대상 카운터 `ai.monthly.cost` 가 이미 있음(새 코드가 돈 것) · 저장된 비율과 설정이 다름.
2. 상태 행 만들기(`copying`·비율·지문) — 커밋.
3. `AiRun.cost_usd = ceil6(cost_krw / 비율)` — `cost_usd = 0` 인 행만, 행마다 `UPDATE … WHERE pk AND cost_usd = 0`(값은 Python `Decimal`, 1,000행씩 키 순서로 끊어 커밋).
4. `AiBudget(테넌트, 월)` 마다 카운터 `ai.monthly.cost`(`scope_key="-"`, `window_key` = 그 달, `used = ceil6(spent / 비율)` 마이크로달러, `reserved = 0`, `window_end` = 그 달 끝)를 만든다 — 이미 있으면 덮지 않는다(재개). 테넌트 하나를 끝내면 상태를 `done`.
옛 pending 을 새 예약으로 잇는 길은 없다. 멈춘 뒤 다시 돌려도 이미 채운 값은 덮지 않는다(`copying` 상태에서 재개).

**`kit_ai.0008` 가드.** 지우기 전에 — `aborted` 행이 있거나 `copying` 이 남았으면 멈춘다. 옛 pending·`AiBudget.reserved ≠ 0`·테넌트 지문이 시작 값과 다르면(= 이전 뒤 옛 writer 가 썼다) **먼저 상태를 `aborted` 로 적어 커밋한 뒤** `RuntimeError` 를 낸다(`atomic = False` 마이그레이션 — 아무것도 지우지 않았고 KRW 원본·USD 산출물은 그대로). 이후 `migrate` 는 `aborted` 를 보고 지문을 다시 잡지 않은 채 같은 오류로 멈춘다 — **자동 복구는 없다**. 복구: 옛 writer 를 멈추고 pending 을 배출한 뒤, 쓰기를 멈춘 상태에서 `migrate` 앞에 뜬 DB 덤프로 되돌려 처음부터 다시 한다(그 덤프 뒤에는 쓰기가 없었으니 잃는 정산이 없다. 멈추기 전에 뜬 덤프는 쓰지 않는다). 그 밖에 `cost_usd` 가 비어 있는(`cost_krw > 0 AND cost_usd = 0`) `AiRun`·맞는 카운터가 없는 `AiBudget` 이 있으면 남은 수를 적어 멈춘다(`aborted` 가 아니다 — 고치고 다시 돌린다).

**되돌림**(`migrate kit_ai 0005` 가 `0008` → `0007_usage_from_ai` → `0006` 순으로). `0008` 되돌림은 칸·표를 다시 만든다(값 0·빈 표). `0007_usage_from_ai` 되돌림: **저장된 비율**을 쓴다(설정이 다르면 멈춤) → 열린 `ai.*` 예약이 있으면 멈춘다(`kit_usage expire` 로 비운 뒤 다시) → 같은 (테넌트, 월) `AiBudget` 이 이미 있으면 덮지 않고 멈춘다 → `AiRun.cost_krw = ceil4(cost_usd × 비율)`(`cost_krw = 0 AND cost_usd > 0` 일 때만) → 카운터 `ai.monthly.cost` 마다 `AiBudget(spent = ceil4(used × 비율), reserved = 0)` → **옮긴 것만** 지운다: `AiRun.usage_reservation` 을 비우고 `ai.monthly.cost` 카운터·`ai.*` 예약·상태 행을 삭제(다른 규칙의 카운터·예약은 그대로). 되돌림은 비상 길이고 정본 복구는 덤프다. 왕복(KRW → USD → KRW)은 근사다 — 원화는 큰 쪽으로만 비율 × 10⁻⁶ + 10⁻⁴ 원 이내(비율 1,400 이면 약 0.0015 원). 다시 앞으로 돌린 값은 **왕복마다 행당 최대 1 마이크로달러**(`cost_usd` 10⁻⁶ USD, 카운터 `used` 1) 올림 오차가 난다 — 산출값을 보존하는 장치는 두지 않는다(시험이 이 한도를 단언).

**앱이 할 일**: 옛 설정 키(`AI` 의 `MONTHLY_LIMIT_KRW`·`PRICES`·`KRW_PER_USD`·`BUDGET_TZ`)를 새 자리로 옮기고(`kit_ai.E301`), `USAGE["MIGRATE_KRW_PER_USD"]` 를 정해 넣고, 위 배포 순서로 `migrate` 한다.

## 고빈도 요청 제한 길 (`REQUESTS_BACKEND="cache"`)

분 창 요청 수 규칙(훅 `BACKEND_CACHE` 가 켜졌을 때 `window=minute` 인 것)은 DB 가 아니라 `KitCache.incr` 로 센다. 키 `usage:<테넌트>:<규칙 key>:<scope_key>:<창 키>`, TTL = 60초 + 여유 60초. 고정 창이라 **거절된 시도도 센다**(DB 길은 롤백으로 세지 않는다). `reserve` 는 캐시 카운터를 `amounts.requests` 만큼 한 번에(원자 증가 `incr(by=n)`) 올려 한도 이하일 때만 올리는 한 연산(`incr_within`)으로 판정하고 — `check` 와 같은 식(`used + amount <= limit`) — 넘으면 아무것도 쓰지 않고 거절한다(큰 예약의 거절이 창을 막아 두지 않고, 보상 감소가 없어 키가 사라졌다 다시 생겨도 남의 카운터를 깎지 않는다. 이 길만 거절된 시도를 세지 않는다). 일·월·누적 창은 늘 DB 다. 한 호출에 둘이 섞이면 DB 카운터를 먼저, 캐시를 같은 `atomic` 의 마지막에 올린다.

- **캐시 오류**: hard 규칙은 닫힌 쪽 — `UsageUnavailable`(503 `usage_unavailable`, `Retry-After: 1`)이고 같은 호출의 DB 쪽은 롤백된다. **DB 로 대신 세지 않는다**(정본이 둘이 되는 것을 막는다). soft 규칙은 통과(경보만 건너뜀). 어느 쪽이든 운영 로그. `record` 는 오류를 삼킨다(이미 일어난 호출).
- **soft** 는 이 길에서 429 를 내지 않고, 넘으면 경보를 창마다 한 번 낸다(`KitCache.add("usage:warned:<키>")` 가 참인 호출 한 번).
- 시작 점검 `kit_usage.E002` 가 공유 캐시가 아닌 설정을 막는다.

## 기록 `record`

```python
record(principal, *, call_type, model, provider=None, usage=Usage(input=0, output=0, cached=0),
       subject=None, at=None) -> Recorded(cost_usd: Decimal | None, unpriced: bool)
```

한 `atomic` 안에서 `entry=call` 요청 수·토큰·비용 규칙의 카운터를 조건 없이 올리고(`(규칙 key, scope_key)` 순서) 그 **뒤에** 일 버킷에 더한다(`requests`+1, 토큰, 비용) — `settle`·`expire` 와 같은 카운터 → 버킷 잠금 순서라 겹쳐도 교착이 없다(PostgreSQL·MySQL 에서 `record` 와 `settle` 의 결정적 겹침 시험). 캐시 길 카운터는 모든 DB 쓰기 뒤에 센다. **관측 전용 — 한도를 못 막는다.** 단가를 모르는 모델은 토큰·요청 수는 더하되 비용은 더하지 않고 `unpriced_requests` 를 올린다(`Recorded.cost_usd=None`). 같은 호출을 두 번 `record` 하면 두 번 더해진다. 바깥 `atomic` 이 롤백되면 함께 롤백된다. 입력 검사: `call_type`(1–64자)·`model`(비지 않음, `provider:` 붙인 이름 160자까지)·`subject`(120자까지)·토큰 0 이상·`at` 은 시간대가 있는 시각 — 어기면 `InvalidArgs`(`fields`), 아무것도 쓰지 않는다. `principal.tenant_id` 가 있는데 현재 테넌트와 다르면 `NotPermitted`.

`check(principal, *, call_type, model="", at=None)` — `entry=call` 요청 수 규칙을 읽기만 하고, 다음 한 건이 한도를 넘으면 `UsageLimitExceeded`.

### 더하기(원자)

읽고 더하고 쓰지 않는다. ① `UPDATE … SET n = n + :d WHERE <키>` — 영향 1행이면 끝. ② 0행이면 세이브포인트 안 `INSERT`. ③ 유일 제약 위반(동시에 다른 호출이 먼저 만듦)이면 세이브포인트만 롤백하고 ① 을 한 번 더 한다. `ON CONFLICT`·`ON DUPLICATE KEY` 에 기대지 않는다. **교착·잠금 시간 초과(PostgreSQL 40P01·40001·55P03, MySQL 1213·1205)는 모듈 안에서 다시 시도하지 않고 `Transient`(503)로 올린다** — 롤백된 트랜잭션의 재시작은 최상위 트랜잭션을 연 쪽의 일이다.

## 입구

한도가 걸리는 입구는 아래 표 하나다. 새 입구를 더하려면 표와 시험(`django/tests/usage/test_entrances.py`)에 먼저 더한다.

| 입구 | 걸리는 규칙 | 방식 | 초과 시 | 상태 |
|---|---|---|---|---|
| HTTP 미들웨어 `UsageGuardMiddleware` | `entry=http`, 경로 표 `call_type` | 경로 접두(가장 긴 것)에 맞으면 한 번 올린다. 인증·테넌트 미들웨어 **뒤**. 권한 검사보다 앞이라 권한 없는 요청도 센다 | 429 + `Retry-After`(뷰 안 부름), 키 없음 400, 캐시 오류 503 | 구현 |
| 뷰 데코레이터 `@usage_limited(call_type, subject=, keys=)` | `entry=http` 요청 수 | 위 조건부 UPDATE. 권한 검사(`require_scope`)보다 **안쪽**에 둔다(권한 없는 호출이 한도를 쓰지 않게). 동기 함수만. `subject`·`keys` 는 인자에서 값을 꺼내는 함수(생략하면 요청·`ToolContext` 에서) | `UsageLimitExceeded` — 감싼 함수는 부르지 않음 | 구현 |
| MCP 도구 | `entry=http` 요청 수 | 도구 핸들러에 `@usage_limited`(`ToolContext.principal` 이 주체) | `isError` 결과 `usage_limit_exceeded` | 구현 |
| `usage.check` 직접 | `entry=call` 요청 수 | 읽기만(소비 없음) | `UsageLimitExceeded` | 구현 |
| `usage.record` 직접 | `entry=call` 요청 수 | 버킷 + 카운터 조건 없이 더함 | 막지 않음(관측 전용) | 구현 |
| 값 쓰기 `set_limit` | — | 테넌트 행 잠금 → `version+1` → 감사 한 행 → 신호 `usage.limit.changed`. 사람(세션·OAuth, 스코프 `usage.manage`)과 관리 명령의 `system`(신뢰된 진입점)만 | 그 밖의 주체 `NotPermitted`, 스코프 없음 403 `insufficient_scope`, 모르는 규칙 400 `unknown_rule`, 값 400 `invalid_args`, 낡은 `version` 409 `usage_limit_conflict` | 구현 |
| `PUT /kit/usage/limits/{규칙 key}` | — | `set_limit` 을 부른다(본문 `limit`·`mode`·`enabled`·`reason`·`version`) | 401·403·400·409 | 구현 |
| `kit_usage limit set` | — | `system` 주체(이력 `via=cli`)로 `set_limit` | `CommandError`(없는 테넌트·규칙·값·까닭) | 구현 |
| `GET /kit/usage/summary` | — | 읽기(`usage.read`) — 일 버킷 집계 | 401·403·400 `invalid_filter` | 구현 |
| `GET /kit/usage/limits` | — | 읽기(`usage.read`) — 효과 규칙·값·출처·카운터 | 401·403 | 구현 |
| `usage.reserve` 직접 | `entry=call` 전부(요청 수·토큰·비용) | 맞는 카운터마다 조건부 UPDATE 로 `reserved` 를 올린다. 바깥 `atomic` 밖에서만 | `UsageLimitExceeded`(카운터 불변), 단가 없는 모델의 비용 hard 규칙 `UnpricedModel`, 바깥 `atomic` 안 `KitConfigError`, 교착 `Transient` | 구현 |
| `usage.settle`·`release`·`expire` | 예약이 잡은 카운터 | 예약 행을 먼저 닫고 카운터·버킷을 쓴다 | 이미 닫힌 예약 `False`(아무것도 안 바뀜) | 구현 |
| ai 호출 `ai.service.run` | `entry=call`, `call_type=ai.<용도>`(월 비용 규칙 `ai.monthly.cost`·앱이 더한 `ai.*` 규칙) | 제공자 `complete` 앞에 `reserve`(요청 1·토큰·비용 상한), 뒤에 `settle`(응답을 잃으면 예약액, 요청이 나가지 않았으면 `release`). 대체 모델은 새 예약. 바깥 `atomic` 밖에서만 | `AiRun` `budget_exceeded` + `AiBudgetExceeded`(`UsageLimitExceeded` 하위, 429 + `Retry-After`) — 제공자 호출 0 | 구현 |
| 주기 작업 `usage.expire`·`usage.prune`·`kit_usage expire`·`prune` | — | 만료 확정·카운터 행 정리(테넌트마다) | 없는 테넌트 `CommandError` | 구현 |
| `kit_usage prices-diff` | — | 원천(Slot `usage.price_source`)의 단가와 `USAGE["PRICES"]` 를 견주기만 한다(표를 고치지 않음) | `--check` 면 차이가 있을 때 종료 코드 1, 바인딩·원천 오류는 `CommandError` | 구현 |
| `kit_usage recompute` | — | 기본 dry-run(쓰기 0), `--apply` 가 버킷마다 조건부 UPDATE. 카운터는 건드리지 않고 `source="import"`·`complete=false` 행은 건너뛴다. 한도를 부르지 않는다 | 잘못된 날짜 `CommandError`, 읽은 뒤 바뀐 버킷은 덮지 않고 보고 | 구현 |
| `GET /kit/usage/metrics` | — | 읽기(`usage.metrics`) — 버킷 합계를 `prometheus`(pull) 어댑터가 렌더 | 401·403, 바인딩 없으면 404 | 구현 |
| `usage.import_buckets` | — | 마이그레이션이 부르는 시스템 입구 — 넣기만, 카운터 불변 | 키가 하나라도 겹치면 `Conflict`(하나도 쓰지 않음), 컷오버 이후·음수 `InvalidArgs` | 구현 |

같은 경로를 미들웨어와 `@usage_limited` 가 같은 규칙으로 두 번 세지 않게 한다 — 규칙의 `call_types` 로 가르거나 한쪽만 쓴다.

LLM 제공자의 `complete` 를 부르는 길은 키트 안에서 `ai/service.py` 한 곳이다 — 그 앞뒤에 `reserve`·`settle` 이 있다. 소스를 AST 로 훑어 지키는 시험이 `django/tests/usage/test_entrances_ast.py` 다(제공자 호출이 늘면 입구 표와 시험에 먼저 더한다).

## 오류

`UnpricedModel(KitConfigError)` — 비용 hard 규칙이 걸린 호출의 모델에 단가가 없다(`reserve`). 배포 설정의 잘못이라 호출을 다시 보내도 같다 — `USAGE["PRICES"]` 에 넣는다.

`UsageLimitExceeded(Rejected)` — `code="usage_limit_exceeded"`, HTTP 429, `headers()` 가 `Retry-After`(창이 끝날 때까지 올림 초, 최소 1). 같은 입력을 지금 다시 보내면 같은 결과(창이 끝나야 달라진다)라 `Rejected` 이고 워커는 재시도로 바꾸지 않는다. `extra` 는 `rule`·`window` 뿐이다 — 한도 값·사용량은 응답에 내지 않는다. 누적 창은 `Retry-After` 가 없다. 계약표 행·벡터: `core.md` 「오류」, `spec/vectors/core/compat/errors/http.json#usage_errors_UsageLimitExceeded`.

`UnknownRule(Rejected)` — `code="unknown_rule"`, 400, `fields.rule_key`. 선언에 없는 규칙 `key` 로 값을 쓰려 함.

`LimitConflict(Conflict)` — `code="usage_limit_conflict"`, 409. `set_limit` 의 `version` 이 지금 값과 다르다 — 읽고 다시 보낸다.

`LimitKeyMissing(Rejected)` — `code="limit_key_missing"`, 400, `extra.rule`. 같은 입력은 같은 결과라 `Rejected`.

`UsageUnavailable(Transient)` — `code="usage_unavailable"`, 503, `Retry-After: 1`(고정). 캐시 길 hard 규칙의 캐시 오류. 일시 오류라 호출자가 다시 시도할 수 있다. 벡터: `http.json#usage_errors_LimitKeyMissing`·`#usage_errors_UsageUnavailable`.

## 데모(예제 앱)

`POST /api/chat`(`@usage_limited("chat")`, 스코프 `booking.read`) — 규칙 `chat.tenant.day`(테넌트당 하루 20번, `entry=http`)가 센다. 답한 뒤 앱이 `usage.record`(fake 모델 `demo-small`)로 호출 하나를 일 버킷에 쌓는다.

채팅 경로 앞문: 경로 표 `/api/chat`(`call_type="chat.edge"`, 키 `visitor`=`X-Visitor-Id` 헤더, `ip`)에 규칙 `chat.visitor.minute`(방문자당 분당 3)·`chat.tenant.minute`(테넌트당 분당 10)·`chat.ip.minute`(IP 당 분당 60)가 걸린다 — 방문자는 4번째 호출부터, 테넌트는 11번째부터 429. `X-Visitor-Id` 가 없으면 400 `limit_key_missing`. 신뢰 프록시 설정이 없으면 날 `X-Forwarded-For` 는 무시된다. 규칙 선언은 예제 앱 `booking/usage.py`, 경로 표는 `config/settings.py`.

관리 화면 없이 HTTP 로: 원장(`admin`)이 `PUT /kit/usage/limits/chat.tenant.day` 로 한 학원의 하루 한도를 올리면 그 학원만 통과하고(다른 학원은 그대로 429) 다음 호출부터 적용되며 감사가 한 행 남는다. 강사(`staff`)는 403, AI 주체의 쓰기는 `NotPermitted`. `GET /kit/usage/summary?group_by=call_type,model,date` 는 용도·모델·날짜별 합과 `unpriced_requests` 를 낸다. 시나리오: `example/tests/test_usage_limits_scenario.py`.

한 바퀴(시나리오 13): `example/tests/test_usage_scenario.py` 가 AI 요약·단가 없는 호출 → 요약 합 → 방문자 분당 한도 429 → 원장의 값 올림(한 학원만 통과, 감사 한 행, AI 주체 거부) → 월 비용 한도 직전 `budget_exceeded` + 429(제공자 호출 0) → 정산이 오지 않은 호출의 만료 확정(`estimated_cost_usd`, `AiRun` `error`) → 가격 대조(표는 그대로)·다시 계산(dry-run 쓰기 0, `--apply` 는 비용만)을 한 시험으로 지난다. 옛 원화 모양 데이터를 이전한 뒤 같은 달 합이 USD 로 맞는지는 마이그레이션을 되돌렸다 올려야 해서 `example/tests/test_usage_migration_demo.py` 가 맡는다. `manage.py demo_seed` 는 지난 사흘의 사용량(`usage.record` — 단가표에 없는 모델 한 종류 포함)을 일 버킷에 채운다. `kit_check` 는 `usage.price_source`·`usage.exporter` 바인딩과 `ALLOW_FAKE`(`kit_core.E151`·`E152`)를 보고, `manage.py check` 는 `kit_usage.E001`–`E004` 를 낸다(`tests/usage/test_usage_kit_check.py`).

## 시험 기준

위치 `django/tests/usage/`. 벡터(`usage/cost`·`usage/window`), 기록·단가 없는 모델·막지 않음·입력 검사, 규칙 합치기·`kit_usage.E001`·`E002`·`E003`·`E004`, 범위·창·soft(`test_usage_scopes`), 입구마다 성공·거부(`test_entrances`·`test_usage_http`·`test_usage_mcp`)와 제공자 호출 한 곳(`test_entrances_ast`), `kit_check` 바인딩·`ALLOW_FAKE`·점검 `E001`–`E003`(`test_usage_kit_check`), 단가표 `E005`(`test_usage_checks`), 캐시 길(`test_usage_cache` — 캐시 오류 닫힘·soft 한 번 경보·거절도 셈), 여러 카운터의 순서·롤백(`test_usage_atomic`), 테넌트 값(`test_usage_limits` — 읽기 순서·A 만 통과·권한 행렬·감사 한 행과 롤백·`version` 충돌·검사·신호·soft 경보 한 번)과 조회·명령(`test_usage_limits_http`), 예약·정산·정리(`test_usage_reservation` — 전이표 벡터·넘침 없음·롤백·`holds` 없는 예약·`charge_reserved`·이중 정산·만료와 정산의 결정적 겹침 두 순서·`UnpricedModel`·바깥 `atomic`·`prune`·`reconcile`·격리·명령·작업)와 예약 경합(`test_usage_reservation_race` — 한도 직전 동시 예약 10건 장벽·두 카운터 반대 순서 교착이 `Transient`), 테넌트 격리, 마이그레이션 되돌림, ai 데이터 이전(`django/tests/ai/test_usage_migration.py` — 이전·비율 없음·옛 pending·기존 카운터·저장된 비율·이어 돌리기·`0008` 직전 지문 검사와 `aborted`·되돌림·다시 앞으로(실제 열 삭제·재생성 그래프로 왕복해 행당 최대 1 마이크로달러 올림을 단언)·`kit_usage` 마이그레이션이 `kit_ai` 에 기대지 않음), 경합(PostgreSQL·MySQL 에서 `record` 20 동시 → 합 20, 한도 N 에 동시 M 호출 → 정확히 N 통과, 두 카운터 동시 → 둘 다 정확히, 첫 `set_limit` 동시 20 → 행 하나·판 20·감사 20, `version=0` 동시 → 정확히 하나, soft 동시 호출 → 경보 정확히 한 번; SQLite 는 순차 시험만).
