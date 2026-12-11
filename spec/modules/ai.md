# ai — AI 실행

LLM 호출을 한 곳으로 모아 모델 교체·비용·프롬프트 판을 관리한다. 승인 큐·자동화 규칙은 K19·K20.

## 설정

```python
SANDCORP_KIT["AI"] = {
    "ROUTES": {"summary.daily": ["anthropic:claude-…", "openai:gpt-…"]},  # 앞이 기본, 뒤는 대체
    "MAX_TOKENS": 1024,          # 프롬프트 판 params 에 없을 때
    "STORE_INPUT": False,        # 입력 원문 저장. 기본은 해시(input_digest)만
    "THINKING_RESERVE": 2048,    # anthropic 생각을 켠 호출의 max_tokens 에 더하는 생각 몫
    "RULE_MAX_DEPTH": 3,         # 규칙 연쇄 깊이 상한(넘는 걸림은 skipped: chain_too_deep)
}
# 단가표(USD / 100만 토큰)와 월 한도는 사용량 모듈의 것이다(아래 「비용」)
SANDCORP_KIT["USAGE"] = {
    "PRICES": {"anthropic:claude-…": {"input": 3, "output": 15, "cached": 0.3}},
    "RULES": [{"key": "ai.monthly.cost", "limit": 36_000_000}],  # 마이크로달러 — 기본 USD 36
}
# 제공자는 자리 `ai.provider`(core.md 「확장」) — 경로 `이름:모델` 의 이름이 키(바인딩 없으면 같은 이름 어댑터)
SANDCORP_KIT["SLOTS"] = {"ai.provider": {"mine": {"adapter": "openai", "account": "main"}}}  # 별칭(선택)
SANDCORP_KIT["ADAPTERS"] = {"ai.provider": {
    "anthropic": {"default": {"ID": "<계정 id>", "OPTIONS": {"API_KEY": "…", "BASE_URL": "…"}}},
    # API 키 대신 workload identity federation: OPTIONS 에 API_KEY 없이 FEDERATION (아래 「FEDERATION」)
    "openai": {"main": {"ID": "<계정 id>", "OPTIONS": {"API_KEY": "…"}}},
}}
```

- 용도 `a.b` 의 경로가 없으면 `a` 를 찾는다. 둘 다 없으면 `ai_not_configured`.
- 시스템 점검: 모르는 제공자 `kit_ai.E001`, 경로 모델의 단가 없음(`USAGE["PRICES"]`) `kit_ai.E002`, 옛 월 예산 키(`AI` 의 `PRICES`·`MONTHLY_LIMIT_KRW`·`KRW_PER_USD`·`BUDGET_TZ`) `kit_ai.E301`, 사용량 앱(`sandcorp_kit.usage`)이 `INSTALLED_APPS` 에 없음 `kit_ai.E302`, anthropic 계정의 자격 설정 틀림(`API_KEY` 와 `FEDERATION` 을 함께 줌·`FEDERATION` 필수 칸 빠짐·모르는 `IDENTITY.KIND`) `kit_ai.E004`. 경로가 부르는 제공자 바인딩은 `ai.provider` 의 `used_keys` 로 코어 점검(`kit_core.E151` 구조·`E152` 정책 — `DEMO_MODE` 에서 원격 제공자, 「fake 허용」 없이 `fake`)이 본다.
- 제공자는 `llm_provider.resolve(이름)` 으로만 얻는다(해석마다 새 인스턴스). `service.run` 은 예약·`AiRun` 기록 전에 용도 경로의 모든 모델(대체 포함)의 제공자를 해석한다 — 설정 오류(`KitConfigError`)면 행·예약액 0, HTTP 500 `internal_error`, 워커 `ai.rules` 는 걸림 `failed`·`misconfigured`(운영 알림). 시험은 `llm_provider.override({"fake": FakeProvider()})`.

## LlmProvider

`complete(LlmRequest) -> LlmResponse`. HTTP 만(SDK 없음).

| 요청 | `model`, `system`, `messages[{role: user·assistant, content}]`, `max_tokens`, `temperature`, `tools[{name, description, input_schema}]`, `response_schema` |
|---|---|
| 응답 | `text`, `json`(response_schema 가 있을 때), `tool_calls[{id, name, input}]`, `usage{in, out, cached}`, `model`, `latency_ms`, `refused` |

- `usage.in` 은 캐시에서 읽지 않은 입력, `cached` 는 캐시에서 읽은 입력. openai 는 `prompt_tokens − cached_tokens` 를 `in` 으로.
- JSON 출력: 어댑터가 스키마를 시스템 지시 끝에 붙이고 답을 JSON 으로 읽는다(코드 울타리는 걷는다). 못 읽으면 응답이 온 오류.
- 거절: anthropic `stop_reason=refusal`, openai `message.refusal` → `refused=true`(오류 아님, 상태 `refused`).
- 오류: HTTP 4xx·5xx 나 본문을 못 읽음 → 「응답 온 오류」(usage 가 있으면 그만큼 과금). 요청 전 실패(관문 거부·연결 실패 — `effect=none`) → 「응답 없는 오류」(최대 비용으로 과금). 요청을 보낸 뒤 응답을 잃음(`OutboundFailed` `effect=possible` — 끊김·시간 초과·압축 응답) → 「불확실」(최대 비용으로 과금, 대체하지 않음).
- 바깥 호출은 관문(core.md 「안전한 외부 HTTP」) — 제공자마다 `configured("ai.provider/<이름>", origins=[BASE_URL 출처], limits=Limits.LLM)`, 키는 `Header` 로 끝점에만. 어댑터는 `Adapter`(`Provider(options, *, account)` — 경계만 만든다, `tools/check_adapters.py`), 시험은 해석한 인스턴스의 `transport = Provider.transmitter(options, network=FakeNetwork(…).network)`. health 는 `GET {BASE_URL}/v1/models`(core.md 「확장」 health).

| 어댑터 | 요청 |
|---|---|
| `anthropic` | `POST {BASE_URL}/v1/messages`, 헤더 `x-api-key`, `anthropic-version: 2023-06-01`. 본문 `model`·`max_tokens`·`system`·`messages`·`temperature`·`tools` |
| `openai` | `POST {BASE_URL}/v1/chat/completions`, `Authorization: Bearer`. `system` 은 첫 메시지(`role=system`), `max_completion_tokens` |
| `fake` | 외부 없음. 답은 마지막 메시지 앞 120자(줄 안의 공백은 하나로, 줄 사이는 「 · 」로 잇는다), usage 는 글자 수. 시험은 정한 답·오류를 차례로 줄 수 있다 |

응답 고정본(문서 예시 모양): `spec/vectors/ai/recorded/{anthropic,openai}/`. 시험은 가짜 HTTP 로 재생만 한다(실호출은 L04).

## FEDERATION

`anthropic` 계정이 API 키 없이 Anthropic workload identity federation(WIF)으로 부른다 — 외부 OIDC 발급자의 짧은 JWT 를 Anthropic 액세스 토큰으로 바꿔 `authorization: Bearer` 로 보낸다. `API_KEY` 만 쓰는 설정은 그대로다(`x-api-key`).

```python
SANDCORP_KIT["ADAPTERS"]["ai.provider"]["anthropic"]["default"] = {"ID": "<계정 id>", "OPTIONS": {
    "FEDERATION": {
        "RULE_ID": "fdrl_…", "ORGANIZATION_ID": "<조직 uuid>",
        "SERVICE_ACCOUNT_ID": "svac_…",   # 선택
        "WORKSPACE_ID": "wrkspc_…",       # 선택 — 규칙이 작업 공간에 걸리면 필요
        "TOKEN_URL": "…",                 # 선택 — 기본 {BASE_URL}/v1/oauth/token
        "IDENTITY": {"KIND": "oidc_client_credentials", "TOKEN_URL": "…", "CLIENT_ID": "…",
                     "CLIENT_SECRET": "…", "RESOURCE": "…", "SCOPE": "…"},   # RESOURCE·SCOPE 선택
        # 또는 {"KIND": "file", "PATH": "/run/secrets/idp-jwt"}
    },
}}
```

| 설정 | 뜻 |
|---|---|
| `FEDERATION.RULE_ID`·`ORGANIZATION_ID` | 필수. 교환 본문의 `federation_rule_id`·`organization_id` |
| `FEDERATION.SERVICE_ACCOUNT_ID`·`WORKSPACE_ID` | 선택. 있으면 본문의 `service_account_id`·`workspace_id` |
| `FEDERATION.TOKEN_URL` | 선택. 기본 `{BASE_URL}/v1/oauth/token` |
| `FEDERATION.IDENTITY.KIND` | 필수. 신원 토큰 공급자 이름(아래) 또는 점 경로(`pkg.mod.Class`) |
| `API_KEY` | `FEDERATION` 과 함께 줄 수 없다 |

시작 검사 `kit_ai.E004`(값은 메시지에 싣지 않는다): `API_KEY` 와 `FEDERATION` 둘 다, `FEDERATION` 이 사전이 아님, `RULE_ID`·`ORGANIZATION_ID`·`IDENTITY`·`IDENTITY.KIND` 빠짐, 모르는 `KIND`(이름 표에도 없고 import 도 안 됨), 그 공급자의 필수 칸 빠짐, `TOKEN_URL` 이 주소가 아님. 검사를 거치지 않고 부르면 같은 틀림이 `KitConfigError`.

### 교환·캐시

- 교환: `POST {TOKEN_URL}` · `content-type: application/json` · 다른 머리 없음. 본문 `grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`·`assertion`(신원 공급자의 JWT)·`federation_rule_id`·`organization_id`, 있으면 `service_account_id`·`workspace_id`. 응답 `access_token`(`sk-ant-oat01-…`)·`token_type=Bearer`·`expires_in`·`scope`. `token_type` 이 있는데 Bearer 가 아니거나 `access_token` 이 없으면 실패. `expires_in` 이 없으면 60초로 본다.
- 호출: `/v1/messages`(POST)·`/v1/models`(GET) 에 `authorization: Bearer <액세스 토큰>` + `anthropic-version`(`x-api-key` 는 없다). 토큰은 관문 `Signer` 로 보낼 때마다 캐시에서 꺼내 그 끝점 요청에만 싣는다(교환 요청에는 없다).
- 캐시: 계정(별칭)·설정(규칙·조직·서비스 계정·작업 공간·token URL)별 프로세스 사전 + 스레드 잠금 — 같은 계정의 동시 호출은 교환 하나를 기다린다. 만료 120초 전에 다시 교환하고, 수명이 240초 미만이면 절반 지점에서 한다. 시각은 코어 clock(`core.clock.now`)이다.
- 401(messages·models): 캐시를 버려 한 번만 다시 교환하고 한 번만 다시 보낸다 — 401 은 처리 전 거부라 재전송이 안전하다. 두 번째 401 은 지금처럼 응답 온 오류(`HTTP 401`). 그 밖 상태는 다시 보내지 않는다. 다시 교환이 실패하면 응답 없는 오류.
- 교환 실패(Anthropic 은 거부를 모두 `401 authentication_error` 하나로 준다)·신원 발급 실패·관문 거부·응답 모양 틀림은 `ProviderError(answered=False, uncertain=False)` — 요청이 나가지 않았다. 메시지는 단계·상태·오류 종류(`type`)만 싣고 비밀·JWT·액세스 토큰·응답 본문의 글은 싣지 않는다(예외·로그·`repr` 모두). health 는 교환 실패를 `down`.
- 관문: 교환 전송기 `configured("ai.provider/anthropic/federation")` 의 출처는 token URL 출처 하나, 신원 전송기 `configured("ai.provider/anthropic/identity")` 의 출처는 발급자 token endpoint 출처 하나. 둘 다 `OUTBOUND.ALLOW` 를 따른다 — 사설 주소·http 발급자는 그 출처를 허용 목록에 넣어야 하고, 아니면 `관문 거부`.

### 신원 토큰 공급자(`IDENTITY.KIND`)

교환마다 새 JWT 를 받는다 — Anthropic 은 `jti` 를 발급자당 한 번만 교환하게 한다. 이름 표는 `ai.federation.IDENTITY_KINDS`(점 경로도 받는다). 공급자는 `build(options, network=)`·`problems(options)`·`fetch(limits=)`·`required` 를 가진 클래스다.

| `KIND` | 칸 | 동작 |
|---|---|---|
| `oidc_client_credentials` | `TOKEN_URL`·`CLIENT_ID`·`CLIENT_SECRET` 필수, `RESOURCE`(RFC 8707)·`SCOPE` 선택 | `POST TOKEN_URL` 폼 `grant_type=client_credentials`·`client_id`·`client_secret`(관문 `FormField` — 그 endpoint 의 POST 에만)·있으면 `resource`·`scope`. 응답 `access_token` 이 JWT(점 둘)여야 한다 |
| `file` | `PATH` | 교환할 때마다 `PATH` 의 JWT 를 읽는다(시험·투영 토큰 같은 다른 환경용) |

JWT 쪽 조건(Anthropic 문서): 서명 RS/ES/PS(EdDSA 불가), 머리 `kid`, `sub`·`iat`·`exp` 필수. 발급자가 이를 만족해야 한다 — 키트는 JWT 를 만들거나 검증하지 않는다.

### Anthropic 쪽 준비

1. **issuer 등록** — Anthropic Console 에서 발급자의 OIDC discovery 주소(`<issuer>/.well-known/openid-configuration`)를 등록한다(서명 키는 그 `jwks_uri` 에서).
2. **서비스 계정** — 호출에 쓸 서비스 계정(`svac_…`)을 만든다. 규칙이 서비스 계정에 걸리면 `SERVICE_ACCOUNT_ID` 로 준다.
3. **규칙(federation rule)** — 범위 `workspace:developer` 로 만들고 매처를 건다: subject(JWT `sub` — client_credentials 면 보통 client id)와 audience(JWT `aud` — `RESOURCE` 로 정한 값). 만들면 `fdrl_…` 가 나온다. 규칙이 작업 공간에 걸리면 `WORKSPACE_ID`(`wrkspc_…`)도 준다.
4. **env 와 설정** — `RULE_ID`·`ORGANIZATION_ID`·(`SERVICE_ACCOUNT_ID`·`WORKSPACE_ID`)·발급자 `CLIENT_ID`/`CLIENT_SECRET` 을 환경 변수로 받아 위 `FEDERATION` 설정에 넣는다. `API_KEY` 는 지운다. 발급자가 사설 주소·http 면 `OUTBOUND.ALLOW` 에 출처를 넣는다. 배포 뒤 `kit_check --health` 가 교환→`GET /v1/models` 까지 확인한다.

**실계정 미확인**: 시험은 가짜 Anthropic·가짜 발급자(`FakeNetwork`)만 쓴다. 위 교환 규약은 Anthropic 공식 문서(workload identity federation 참조)를 따랐고 실계정으로 확인하지 않았다 — 처음 붙일 때 확인할 곳: 교환 본문 칸 이름, 거부 응답 모양(모두 `401`), 규칙 매처(subject·audience) 값.

## PromptVersion

| 필드 | 뜻 |
|---|---|
| `key`, `version` | 유일. 판은 고치지 않고 새로 더한다 |
| `system`, `template` | 템플릿 변수는 `{{ 이름 }}`. 값 속의 `{{ }}` 는 다시 해석하지 않는다. 빠진 변수는 400 `prompt_variable_missing` |
| `params` | `max_tokens`, `temperature` |
| `output_schema` | 있으면 JSON 출력 |
| `active` | 키마다 하나. `publish` 가 새 판만 활성으로 |
| `created_by` | 기본 판은 `default` |

코드는 기본 판을 등록한다(앱의 `prompts.py` 에서 `default_prompt(key, template=…, system=…, params=…)`). 키의 판이 DB 에 없으면 첫 실행 때 기본으로 1판을 만든다. 실행은 그때의 활성 판을 기록한다 — 판을 바꾼 뒤에는 새 실행만 새 판.

## 생각 끄기·잘림 알아보기

anthropic 은 요청에 `thinking` 을 늘 명시한다(`adaptive` 또는 `{"type": "disabled"}`) — 생각이 기본으로 켜진 모델(예: Haiku 5.5)에서 생각 토큰이 `max_tokens` 를 먹기 때문이다. 앱은 용도별로 `service.run(..., thinking="off"|"adaptive", effort="low"|"medium"|"high"|"xhigh"|"max")` 로 고르거나, 프롬프트 판 `params` 의 같은 이름(`thinking`·`effort`)에 둔다. 안 주면 `adaptive`·모델 기본 effort. `max_tokens`(params)는 **답 길이**이고, anthropic 은 생각을 켠 호출에 `AI.THINKING_RESERVE`(기본 2048)를 더해 보낸다(`llm.output_ceiling` — 예약액도 그 값). 끈 호출은 그대로. 모델이 허용하지 않는 조합(예: Haiku 5.5 의 `off` + `xhigh`·`max`)은 제공자가 400 으로 돌려준다. 다른 제공자는 두 값을 읽지 않는다.

잘림: 제공자 `stop_reason` 이 `max_tokens` 면 `output.stop_reason`·`output.truncated=true` 로 남는다(글 답은 `ok`). JSON 을 기대한(`output_schema`) 호출은 잘린 글을 읽지 않고 `error`·`error_code=output_truncated` 로 끝나(과금은 usage 만큼) `raise_for` 가 `ai_unavailable`(503, `extra.reason="truncated"`)을 낸다 — 「JSON 못 읽음」과 구분하려면 `service.truncated(run)`. 새 HTTP 오류 code 는 없다.

## AiRun

`id`(ULID), `tenant`, `purpose`, `prompt_version`, `provider`, `model`, `input_ref`(대상), `input_digest`(sha256(system + 빈 줄 두 개 + 렌더한 입력)), `input_text`(STORE_INPUT 일 때만), `output{text, model, stop_reason?, truncated?, json?, tool_calls?}`, `usage{in, out, cached}`, `cost_usd`(실제 비용, 정산 전 0 — 소수 6자리), `usage_reservation`(FK, 널 — 잡은 사용량 예약), `month`, `latency_ms`, `status`, `error`, `error_code`(`provider_uncertain`·`output_truncated`·`usage_limit:<규칙 key>` 또는 빈 값), `principal`(내부 사용자 id, 없으면 `iss sub`), `principal_kind`, `fallback_from`, `created_at`, `settled_at`.

| 상태 | 뜻 |
|---|---|
| `pending` | 예약하고 호출 중(정산 전) |
| `ok` | 답을 받아 정산 |
| `refused` | 모델이 거절. 받은 usage 로 정산 |
| `error` | 제공자 오류, 또는 예약 시한(15분)이 지나도 정산되지 않아 사용량 `expire` 가 예약액으로 확정(`error` 가 `unsettled: …`) |
| `budget_exceeded` | 사용량 한도(`ai.*` 호출에 걸린 규칙)를 넘어 호출하지 않음(비용 0, 예약 없음, `error_code=usage_limit:<규칙 key>`) |

## 비용

- 단가표 `USAGE["PRICES"]`, 월 한도 규칙 `ai.monthly.cost`(`kit_ai` 가 코드로 선언 — 테넌트·월·`cost_usd`·hard·`call_types=["ai.*"]`, 기본 USD 36)는 사용량 모듈(spec/modules/usage.md)이 갖는다. 값은 `USAGE["RULES"]`·테넌트별 `UsageLimit` 로 바꾼다. 달은 `USAGE["TZ"]` 달력 월.
- 비용(USD) = (in × 입력 단가 + out × 출력 단가 + cached × 캐시 단가) ÷ 100만, 소수 6자리 올림. 캐시 단가가 없으면 입력 단가.
- 예약액(최대 비용) = 입력 추정 × 입력 단가 + `max_tokens` × 출력 단가. 입력 추정 = (system + 메시지 + 스키마·도구 글자)의 UTF-8 바이트 ÷ 2, 올림(한글 한 자 1.5, 영문 한 자 0.5 토큰으로 넉넉히).
- 예약: 호출 앞에 `usage.reserve(principal, call_type="ai.<용도>", model="<제공자>:<모델>", amounts=Amounts(requests=1, tokens=입력 추정 + max_tokens, cost_usd=예약액), subject="<kind>:<sub>")`. 넘으면 예약 없이 `budget_exceeded` `AiRun` 행(호출 0)과 `AiBudgetExceeded`. 예약은 자기 트랜잭션으로 커밋하므로 `run` 을 바깥 `atomic` 안에서 부르면 `KitConfigError`(시험 제외). 같은 한도를 동시에 치는 호출은 `usage` 의 조건부 UPDATE 로 넘침이 없다.
- 정산: `usage.settle(reservation, usage)` — **예약 행을 먼저** 닫고 `AiRun`(`settled_at IS NULL` 조건)을 나중에 잠근다. 월 경계를 넘긴 호출도 예약이 잡은 카운터(`holds`)에 정산.
- 실패: 응답 온 오류는 받은 usage 만큼(없으면 0). 보낸 뒤 응답을 잃으면(`effect=possible`) `charge_reserved=True` 로 예약액 전부 확정. 요청이 나가지 않았으면(`effect=none` — 연결 실패·사설 주소·http 주소 등) `usage.release` 로 전액 돌려주고 비용 0. 대체 모델로 넘어가면 새로 예약한다.
- 만료: 시한(예약 TTL, 기본 15분)이 지나도 정산이 안 온 예약은 `usage.expire` 가 예약액으로 확정하고, `usage.reservation.expired` 구독(`budget.expire_run`)이 그 예약의 열린 `AiRun` 을 `error`(`unsettled`, 비용 = 예약액)로 닫는다. 잠금 순서는 예약 행 → `AiRun`. 옛 주기 작업 `ai.settle_stale` 은 없다.
- 표시 환산 `*_krw` 는 설정 `USAGE["DISPLAY_KRW_PER_USD"]` 가 있을 때만 응답에 더한다.
- 옛 원화 데이터(`AiRun.cost_krw`·`reserved_krw`·`AiBudget`)는 `kit_ai.0007_usage_from_ai`(KRW → USD, `USAGE["MIGRATE_KRW_PER_USD"]`, **멈춘 배포 전용**)가 `AiRun.cost_usd` 와 카운터 `ai.monthly.cost` 로 옮기고 `kit_ai.0008_drop_krw` 가 직전 가드(옛 쓰기 흔적이 있으면 `aborted` 로 멈춤) 뒤 칸·표를 지운다. 배포 순서·비율·되돌림·복구는 spec/modules/usage.md 「ai 데이터 이전」.
- 벡터: `spec/vectors/ai/cost.json`.
- 전이표 `ai.budget.AI_RUNS`(spec/modules/core.md 「상태 전이표」, 벡터 [`vectors/ai/transitions.json`](../vectors/ai/transitions.json)): 생성 `pending`·`budget_exceeded`(`reserve` — `check_initial`), `settle_ok`·`settle_refused`·`settle_error` 는 출발 상태 조건 없이 guard `settled_at IS NULL` 만(두 번째 정산은 0행 → `settle` 이 거짓). 만료 구독(`expire_run`)은 `settle_error` 를 부른다. 다른 도착 상태로 `settle` 하면 `KitConfigError`.

## 흐름

`run(principal, purpose, variables=…, input_ref=…, prompt_key=None) -> AiRun`

1. 프롬프트 키(기본은 용도)의 활성 판을 고르고 변수를 넣는다.
2. 용도 경로의 앞 모델부터: 예약 → 호출 → 정산. 한도에 걸리면 거기서 끝(`budget_exceeded`, 대체로 넘어가지 않음). 요청이 나가지 않은 오류(`effect=none`)는 예약을 돌려주고 다음 모델로.
3. 제공자 오류면 다음 모델로 넘어가 **새로 예약**한다(`fallback_from` 이 앞 실행). 모델마다 한 번. 단 「불확실」(보낸 뒤 응답 잃음)은 과금됐을 수 있어 넘어가지 않는다 — 예약액으로 정산하고 `error_code=provider_uncertain`, `raise_for` 는 503.
4. 끝난 실행마다 `ai.run.completed`.

`raise_for(run)`: ok 가 아니면 `ai_budget_exceeded`(429 — `UsageLimitExceeded` 의 하위, `Retry-After` 는 창 끝까지, `extra` 는 `rule`·`window`·`ai_run`)·`ai_refused`(422)·`ai_unavailable`(503).

privacy 모듈이 설치돼 있으면 변수를 `scrub_input` 으로 거른 사본으로 프롬프트를 렌더한다 — `pii` 표시 필드 이름의 키는 종류 규칙으로 마스킹, 나머지 글 속 주민번호·전화·메일 꼴은 `scrub_text`. 모델에 보내는 입력·`input_digest`·`input_text` 모두 거른 글이다(원문이 이 모듈을 나가지 않는다). 설치하지 않으면 변수 그대로(규약은 spec/modules/privacy.md 「표시와 훅」).

## 승인 큐

AI 초안·MCP 요청을 바로 실행하지 않고 사람 결정을 거쳐 실행한다. 승인 큐는 권한을 늘리지 못한다.

### Action

코드로 등록하는 실행 단위. 앱의 `actions.py` 를 `kit_ai` 가 읽는다.

```python
@action("inquiry.reply", scope="inquiry.reply", target=<payload → 행>, preview=<payload → 표시용>,
        approval="human", draft_field="body")
def reply(ctx: ActionContext, payload) -> JSON: ...   # ctx.principal · ctx.execution_key · ctx.proposal
```

| 항목 | 규약 |
|---|---|
| `execute` | 같은 `execution_key`(= 제안 id)로 다시 불려도 외부 효과 한 번. 알림은 `idempotency_key` 에 키를 넣는다 |
| `target` | 제안이 가리키는 행. 만들 때 판(`target_version`)을 적고 실행 직전 비교 |
| 판 | 행의 `version` 정수 → `updated_at` → 열 값 전체의 해시(어느 열이 바뀌어도 다르다) |
| `draft_field` | 승인 때 고친 `draft_text` 가 들어갈 payload 키. 없으면 초안 수정 거부(`invalid_args`) |
| `approval="human"` | 규칙 mode 가 auto 여도 사람 승인(K20). mcp·manual 제안은 언제나 사람 승인 |

### Proposal

| 필드 | 뜻 |
|---|---|
| `id` | ULID. `execution_key` 와 같다 |
| `action_key`·`target_type`·`target_id`·`target_version` | 동작과 대상(`app_label.model`·pk·판) |
| `payload`·`draft_text`·`reason` | 실행 인자, AI·사람 초안(draft_field 값), 근거 3줄 이내 |
| `ai_run` | 초안을 쓴 실행(없으면 사람·MCP 요청) |
| `origin` | `manual`·`mcp`(`rule` 은 K20) |
| `requested_by_user`·`requested_via`·`requested_scopes` | 요청자 user_id, web·api·mcp, 요청 당시 위임 상한(주체의 실효 스코프) |
| `rule_owner_user` | 규칙발이면 규칙 owner(K20) |
| `status`·`version` | 아래 표, 낙관적 잠금 |
| `decision_kind`·`decided_by_user`·`decided_at`·`decision_note`·`edited` | 결정 |
| `expires_at` | 만든 뒤 `PROPOSAL_TTL_HOURS`(기본 72) |
| `lease_until`·`attempts`·`result`·`failure`·`executed_at` | 실행 임대·시도 수·결과·실패 까닭 |

| 상태 | 다음 |
|---|---|
| `pending` | `approved`(승인)·`rejected`(반려)·`expired`(시한) |
| `approved` | `executing`(실행이 잡음)·`expired` |
| `executing` | `executed`·`failed`. 임대(`EXECUTE_LEASE_SECONDS`, 기본 300)가 끝나면 워커가 다시 잡는다. 끝 쓰기는 잡은 시도(`attempts`)이고 임대가 살아 있을 때만(E2 #81) |

모든 전이는 조건부 갱신(`WHERE status=… AND version=… AND expires_at > now`)이다. 영향 0 이면
409 `proposal_conflict` — 동시 승인 2건, 승인과 반려 동시에서 하나만 이긴다.

### 제안

`queue.propose(principal, action_key, payload=…, origin="manual"|"mcp", draft_text=None, reason="", ai_run=None)`

- 요청자는 사람(`user_id`)이어야 하고 그때 `check(요청자, action.scope, target)` 이 허가여야 한다(거부·제안 0).
- `draft_text` 를 안 주면 `payload[draft_field]`.
- 요청자·스코프·객체 규칙 검사를 **모두 지난 뒤**(권한 없는 요청이 `invalid_args` 로 가려져 거부 보안 기록을 잃지 않게), `payload`(키·값, 중첩 포함)·`draft_text`·`reason` 에 NUL(`U+0000`)이 있으면 `invalid_args`(400, `fields` 는 `payload.<경로>`·`draft_text`·`reason` → `["nul"]`)로 거부하고 제안 행을 만들지 않는다. 승인 뒤 그대로 실행되는 인자라 다른 글자로 바꿔 저장하지 않는다(PostgreSQL 은 NUL 을 저장하지 못한다). 규칙 제안(`propose_rule`)도 같다.
- `ai.proposal.created`.

### 결정

`queue.approve(principal, id, draft_text=None, version=None, note="")` · `queue.reject(principal, id, note=…, version=None)`

| 검사 | 거부 |
|---|---|
| 키트 웹 세션 주체(`iss=kit:session`, `via=web`). Bearer 토큰(api·mcp)은 결정 못 함 | 403 `session_required`(보안 기록 `ai.proposal.decide`) |
| HTTP 는 최근 인증(10분) | 401 `reauth_required` |
| 스코프 `ai.approve` | 403 `insufficient_scope` |
| 결정자 `user_id` 가 `requested_by_user`·`rule_owner_user` 와 다르다(어느 경로로 요청했든) | 403 `self_approval`(보안 기록) |
| 승인은 결정자도 그때 `check(결정자, action.scope, target)` | 403 `insufficient_scope` |
| `draft_text`·`note` 에 NUL(`U+0000`) — 위 권한 검사를 **모두 지난 뒤**(권한 없는 요청이 `invalid_args` 로 가려져 거부 보안 기록을 잃지 않게). `reject` 는 `note` | 400 `invalid_args`(`fields`: `draft_text`·`note` → `["nul"]`), 제안은 그대로 `pending` |
| 조건부 전이 | 409 `proposal_conflict` |

승인에서 `draft_text` 가 다르면 `payload[draft_field]`·`draft_text` 를 바꾸고 `edited=true`. 승인 커밋 뒤
같은 요청에서 바로 실행한다. 결정마다 `ai.proposal.decided`.

### 실행

`queue.execute(id)` — `approved → executing`(또는 임대가 끝난 `executing`)을 조건부로 잡은 쪽만 돈다.

모든 시도(재시도 포함)의 실행 직전 검사(차례대로, 거부면 `failed` 와 `failure`):

| 검사 | failure |
|---|---|
| 근원(요청자)의 활성 멤버십 | `origin_inactive` |
| `check(근원, scope, target)` — 근원 스코프 = `requested_scopes` ∩ 요청자의 지금 역할, 객체 규칙은 요청자 신원 | `forbidden`(보안 기록) |
| 사람 결정이면 `check(승인자, scope, target)` — 승인자의 지금 역할 | `approver_revoked`(보안 기록) |
| 대상 행이 문맥 테넌트 안에 남아 있다(모든 시도) · 판이 `target_version` 그대로(첫 시도만) | `target_changed` |

통과하면 실행 주체 `Principal(iss="kit:ai", sub="proposal:<id>", kind="ai", via="ai", scopes=근원 스코프,
membership_id=근원 멤버십)` 로 `execute(ctx, payload)`. 감사 문맥 `meta` 에 `proposal`·`approved_by`·
`requested_by`·`ai_draft`. `KitError` 는 그 코드로 `failed`, 다른 예외는 `internal_error`.
재시도(임대 만료 뒤)도 권한 검사(자동 자격·근원·승인자)와 대상 존재를 다시 보고 같은 키로 부른다. 대상
판 비교만 첫 시도에 한한다 — 첫 시도의 효과가 판을 바꿨을 수 있어 남의 바꾸기와 구분할 수 없다.
끝나면 `ai.proposal.executed`(executed·failed).

감사(변경, 대상 `proposal`): `proposal.created`·`proposal.approved`·`proposal.rejected`·
`proposal.executed`·`proposal.failed`(meta `failure`).

워커 `ai.proposals`(매분, 테넌트마다, 놓치면 건너뜀): 시한 지난 `pending`·`approved` → `expired`,
남은 `approved`(승인 커밋 직후 죽은 프로세스) 실행, 임대가 끝난 `executing` 재실행(100건씩).

### MCP 사람 승인 도구

`@tool(..., approval="human", action="<동작 키>")` — 도구 스코프는 동작 스코프와 같아야 한다(점검
`kit_ai.E003`). `confirm` 과 함께 쓰지 않는다. `tools/call` 은 handler 를 부르지 않고 검사를 지난 인자로
`propose(origin="mcp")` 를 해 `{"status": "pending_approval", "proposal_id"}` 를 돌려준다(감사
`mcp.tool.called` outcome `pending_approval`). 스코프 없는 토큰은 목록에 없고 부르면 입구 거부(제안 0).

## 자동화 규칙

`Rule`(테넌트): `name`, `trigger`(이벤트 이름), `condition`, `purpose`(용도 경로), `prompt_key`(빈 값이면
용도 이름), `action_key`, `mode`(auto·approve), `scopes`, `enabled`, `owner`(user_id), `version`.

**저장** `rules.save_rule(owner, …)` — 스코프 `ai.manage`, owner = 부른 사람(사람 사용자만).
- 규칙 스코프가 owner 스코프보다 넓으면 403 `rule_scope_exceeds_owner`(보안 기록, 저장 0).
- 규칙 스코프가 동작 스코프를 덮지 않으면 400 `invalid_args`(`scopes: ["action"]`).
- `mode=auto` 로 만들기·바꾸기는 키트 웹 세션만(사람 승인을 걷어낸다) — 아니면 403 `session_required`.
- 권한을 넓히는 바꾸기(`set_rule` 의 auto 로 올리기·다시 켜기, 꺼진 규칙 포함)도 규칙 스코프가 바꾸는
  사람 스코프와 owner 지금 역할 안이어야 한다 — 아니면 403 `rule_scope_exceeds_owner`(보안 기록, 바꾸기 0).
  끄기·approve 로 내리기는 `ai.manage` 만으로 된다.
- 켜기/끄기·mode 바꾸기 `rules.set_rule` 은 `version` 조건부 갱신(어긋나면 409 `proposal_conflict`),
  감사 `rule.toggled`, 신호 `ai.rule.toggled`.

**조건**: `[{"field", "op", "value"}, …]` 모두 참(빈 목록은 참). 연산자 `eq`·`ne`·`gt`·`gte`·`lt`·`lte`
(수끼리·글자끼리만, 섞이면 거짓)·`in`(값 목록)·`contains`(글자 포함·목록 원소)·`exists`(값이 참이면
있음). 확장 `@rules.operator("이름")`. 저장 때 모르는 연산자·모양은 400.

**걸림** `rules.fire(event, fields={…}, dedupe=None)` — 업무 트랜잭션 안에서 부른다. 문맥 테넌트의 켜진
규칙 중 `trigger == event` 이고 조건이 맞는 규칙마다 `RuleRun`(pending)을 쌓는다. `(rule, dedupe_key)`
유일 — 같은 키는 한 번만(주기 회차는 `JobContext.idempotency_key`, 대상은 `booking:<id>` 따위). 업무가
롤백되면 걸림도 없다. 주기 트리거는 `kit_jobs` 작업이 이벤트를 쏜다.

**연쇄 상한** 규칙발 제안을 실행하는 동안 쏜 이벤트의 걸림은 `depth` = 부모 걸림 `depth` + 1(규칙 밖은 0).
`depth > RULE_MAX_DEPTH`(기본 3)면 그 걸림을 `skipped: chain_too_deep` 으로 남기고 실행하지 않는다(경고 로그).

**처리** 워커 `ai.rules`(매분) → `rules.process_due()`: pending 과 임대(5분)가 끝난 running 을 잡는다
(조건부 갱신, `attempts` 1 증가, 3번 넘으면 `failed: attempts_exhausted`).
1. 규칙이 꺼졌으면 `skipped: rule_disabled`. owner 비활성이면 `failed: origin_inactive`.
2. AI 실행 — 실행 주체 `iss=kit:ai`, `sub=rule:<id>`, 스코프 = 규칙 스코프 ∩ owner 지금 역할. 변수 =
   이벤트 필드. ok 가 아니면 `failed: ai_<상태>`(예: `ai_budget_exceeded`, 제안 0). 프롬프트 오류는
   `failed: <오류 코드>`.
3. 제안 payload = 이벤트 필드 + AI JSON 출력(객체면 덮어씀) + 동작 `draft_field` ← AI 글(JSON 에 없으면).
4. `queue.propose_rule` 과 걸림 `done`(제안 id)을 한 트랜잭션에. 끝 상태는 잡은 회차(`attempts`)이고
   임대가 살아 있을 때(`lease_until >= now`)만 쓴다 — 임대가 끝났으면(다른 워커가 끝냈든 아직
   아무도 다시 잡지 않았든) 이쪽 제안을 되돌린다(제안 중복 0, E2 #81). 근원이 그 동작을
   그 대상에 못 하면 `failed: insufficient_scope`(보안 기록, 제안 0).
5. 제안이 auto(approved)면 커밋 뒤 바로 `execute`. 실패해도 `ai.proposals` 워커가 이어 실행한다.

**auto 경로**: 자격 = `origin=rule` + 규칙 `enabled`·`mode=auto` + 동작 `approval` 이 `"human"` 아님.
자격이면 제안을 `approved`·`decision_kind=auto`·`decided_by_user=""` 로 만들고(감사 `proposal.created`
뒤 `proposal.approved` meta `decided_by: auto(rule=<id>)`, 신호 created·decided) 사람 승인과 같은
`approved → executing` 조건부 전이를 탄다. 실행 직전(모든 시도) 「자동 자격 재확인」 — 규칙이 꺼졌거나
approve 가 됐거나 동작이 사람 승인 강제면 `failed: auto_revoked`(외부 효과 0, 승인 대기로 넘기지 않는다
— 규칙이 다시 걸리면 새로 제안). 근원 = 규칙 owner(규칙 스코프 ∩ owner 지금 역할), 객체 규칙·대상 판
검사는 사람 경로와 같다. 실행 감사 meta `approved_by: auto(rule=<id>)`, `rule: <id>`. 그 밖(approve
규칙, 사람 승인 강제 동작, mcp·manual)은 언제나 pending — owner 는 자기 규칙의 제안을 결정하지 못한다
(`self_approval`).

**집계**(HTTP `GET rules`): `runs_7d`(7일 걸림 수), `auto_7d`(7일 auto 제안 수), `pending`(지금 대기 제안),
`failed_7d`(7일 실패 걸림 + 실패 제안).

### AI 초안 표시

`AiAuthored(target_type, target_id, field, ai_run, proposal, edited)` — AI 글을 필드에 저장하는 동작은 같은
트랜잭션에서 `authored.mark(obj, field, ai_run=…, proposal=…)`, 사람이 그 필드를 고치는 서비스는
`authored.touched(obj, field)`(→ `edited=true`). UI 배지는 `authored.badges(obj)` → `{필드: {ai_run, proposal,
edited}}`. 실행 감사 meta `ai_draft: true`(제안에 `ai_run` 이 있을 때).

## HTTP

`api.add_router("kit/ai/", router(<요청 → 주체>))`(`ai.http`, extra `ninja`). 모양은 `spec/openapi/ai.yaml`.
approve·reject 는 최근 인증을 본문보다 먼저 보고, `PATCH rules/{id}` 는 모르는 키·타입 → `mode="auto"` 면 최근 인증 →
`version` 타입 순으로 본다.

| 길 | 스코프 | 답 |
|---|---|---|
| `GET runs?purpose=&status=` | `ai.read` | `{"data": [실행…]}` 새것부터 50건 |
| `GET budget` | `ai.read` | `{"month", "limit_usd", "spent_usd", "reserved_usd"}` 이번 달(문자열, 소수 6자리) — `USAGE["DISPLAY_KRW_PER_USD"]` 가 있으면 `limit_krw`·`spent_krw`·`reserved_krw`(원 단위 반올림)도 |
| `GET proposals?filter[status]=` | `ai.approve` | `{"data": [제안…]}` 새것부터 50건. 제안에 `preview`(동작의 표시용)·`ai_draft` |
| `POST proposals/{id}/approve {draft_text?, version?, note?}` | `ai.approve` + 동작 | 실행 뒤 제안 |
| `POST proposals/{id}/reject {note, version?}` | `ai.approve` | 반려된 제안. `note` 필수 |
| `GET rules` | `ai.read` | `{"data": [규칙 + 집계…]}` 이름순 |
| `PATCH rules/{id} {enabled?, mode?, version?}` | `ai.manage` | 바뀐 규칙. `mode: "auto"` 는 웹 세션(+최근 인증) |
| `GET rules/{id}/runs` | `ai.read` | `{"data": [걸림…]}` 새것부터 50건(`status`·`failure`·`ai_run`·`proposal`) |
| `GET connections` | `ai.read` | `{"data": [{kind, name, status, scopes, detail}…]}` — `mcp`(이 테넌트에 동의가 살아 있는 클라이언트, 스코프 = 동의 합, 사용자 수), `notify`(채널 어댑터, `fake`·`configured`), `ai`(제공자별 용도·모델). 비밀은 싣지 않는다. 항목마다 표시 이름 `label`·`kind_label`·`status_label` 과 권한 범위 `abilities`(할 수 있는 일, 사람 말) — 아래 「표시 이름」 |

## 데모

대시보드 `/dashboard`(스코프 `booking.read`) — 오늘(서울) 예약 수(전체·요청·확정·취소)와 수강생 수, 「요약 만들기」 버튼(`POST /dashboard/summary`)이 `summary.daily` 를 `fake` 제공자로 부른다. 한도(`ai.monthly.cost`)를 넘으면 같은 화면에 429 와 `ai_budget_exceeded`(제공자 호출 0). 실행 기록·예산은 원장(`ai.read`)만. 시나리오 시험 `example/tests/test_dashboard_ai.py`.

문의 답장(`Inquiry`) — 상담 역할(`counselor`: `inquiry.read`·`inquiry.reply`·`ai.approve`) 직원 A 가
`POST /api/inquiries/{id}/draft` 하면 `reply.inquiry`(fake) 초안으로 `inquiry.reply` 제안(pending, 201).
A 는 자기 제안을 승인하지 못하고(`self_approval`), 다른 상담 직원 B 가 웹 세션에서 초안을 고쳐 승인하면
AI 주체가 메일(템플릿 `inquiry.reply`, 멱등 키 `proposal:<id>`)을 쌓고 문의를 `answered` 로. MCP 도구
`reply_inquiry`(사람 승인)는 제안만 만든다. 시나리오 시험 `example/tests/test_inquiry_reply.py`.

자동화 규칙 넷(`booking/automation.py`, 원장이 `install_rules` 로 깐다 — owner = 원장):

| 규칙 | 트리거 | 동작(스코프) | mode |
|---|---|---|---|
| 신규 예약 분류 | `booking.created` — 예약 `post_save`(어느 입구로 만들어도, `bulk_create` 제외), 조건 `status = requested` | `booking.classify`(`booking.classify`) → `tag`(trial·regular·makeup·other, 모르면 other) + `AiAuthored` | auto |
| 미납 독촉 초안 | `booking.unpaid` — 작업 `booking.unpaid_rule`(매일 10:00, 신청 1일 넘은 미확정, 예약마다 1회) | `booking.remind_unpaid`(`booking.remind`) 메일 `booking.unpaid` | approve |
| 결석 연락 초안 | `booking.absent` — `automation.mark_absent`(처음 표시 때만) | `booking.contact_absent`(`booking.remind`) 메일 `booking.absent` | approve |
| 일일 요약 | `booking.daily` — 작업 `booking.daily_rule`(매일 08:00, 회차마다 1회) | `booking.daily_summary`(`booking.summarize`) → `DailySummary` + `AiAuthored` | auto |

approve 규칙의 초안은 원장 본인이 승인하지 못하고 다른 원장이 승인해야 메일이 나간다. 시나리오 시험
`example/tests/test_automation_rules.py`.

관리자 UI(`@sandcorp-kit/ui`, 데모 `example/web`)가 쓰는 JSON(`spec/openapi/core.yaml` 태그 `demo`):

| 입구 | 스코프 | 규칙 |
|---|---|---|
| `GET /api/dashboard` | `booking.read` | 숫자 넷·이달 추이·할 일·오늘 요약. 할 일 `ai.pending` 은 `ai.approve`, `ai.failed` 는 `ai.read` 보유자에게만 싣는다 |
| `POST /api/dashboard/summary` | `booking.read` | `summary.daily` 실행 → 201 `{text, ai_run, created_at}` |
| `POST /api/bookings/search` | `booking.read` | `search.booking` 출력에서 허용 칸(`status`·`course__name`·`starts_at__gte/lte`) 중 읽을 수 있는 것만 목록 조건으로. 없으면 `q` |
| `GET /api/bookings/{id}/next` | `booking.read` | 후보 `remind_unpaid` — 미확정·`booking.remind` 보유·열린 제안 없음 |
| `POST /api/bookings/{id}/next/{key}` | `booking.remind` | 후보 조건을 다시 건 뒤 `remind.unpaid` 초안을 승인 대기 제안으로(201). 후보가 아니면 404 |

자동화 화면은 `GET /kit/ai/rules`·`/kit/ai/connections`(`ai.read`), 규칙 켜고 끄기 `PATCH /kit/ai/rules/{id}`
(`ai.manage`), 실행 기록·승인·반려 `/kit/ai/proposals…`(`ai.approve`, 최근 인증 — 401 `reauth_required` 면
`POST /kit/auth/reauth/` 뒤 다시)만 부른다. 화면은 서버가 내준 칸·권한만 그리고 권한이 없으면 버튼을 만들지
않는다 — 막는 것은 언제나 서버다. 데모 시각은 `DEMO_NOW` 에서 출발해 흐른다(`booking/clock.py`, 멈추면 ULID·
감사 순서가 흔들린다). 시나리오 시험 `example/tests/test_ui_dashboard_automation.py`, 브라우저 시험
`example/web/e2e/{dashboard,automation,import,visual}.spec.ts`.

## 표시 이름

화면은 코드 이름(트리거·용도·동작·채널·상태)을 그리지 않고 서버가 준 이름을 그린다. 코드는 툴팁으로만.

- 규칙: `trigger_label`·`purpose_label`·`action_label`. 제안: `action_label`.
- 이름 찾는 순서: 설정 `SANDCORP_KIT["AI"]["LABELS"]`(`{코드: 이름}`) → 키트가 아는 이름(연결 종류·알림 채널·시험용 제공자·상태, `sandcorp_kit.ai.labels.KIT_LABELS`) → 동작은 `description` → 코드 그대로.
- 연결 `abilities`: `notify` 는 「<채널 이름>으로·로 알림 보내기」(조사는 끝 글자 받침으로 고른다 — 괄호로 끝나면 괄호 앞 글자; 한글로 끝나지 않으면 조사 없는 「알림 보내기 · <채널 이름>」), `ai` 는 용도마다 「<용도 이름> 작성」, `mcp` 는 동의 스코프마다 그 이름.
- 규칙 실행 제안의 `reason` 은 「규칙 「<이름>」」 — 이벤트 코드를 붙이지 않는다.
