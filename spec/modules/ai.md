# ai — AI 실행

LLM 호출을 한 곳으로 모아 모델 교체·비용·프롬프트 판을 관리한다(docs/design.md M5 「실행」). 승인 큐·자동화 규칙은 K19·K20.

## 설정

```python
SANDCORP_KIT["AI"] = {
    "ROUTES": {"summary.daily": ["anthropic:claude-…", "openai:gpt-…"]},  # 앞이 기본, 뒤는 대체
    "PRICES": {"anthropic:claude-…": {"input": 3, "output": 15, "cached": 0.3}},  # USD / 100만 토큰
    "KRW_PER_USD": 1400,
    "MONTHLY_LIMIT_KRW": 50000,  # 테넌트별 달 한도
    "BUDGET_TZ": "Asia/Seoul",   # 달 경계
    "MAX_TOKENS": 1024,          # 프롬프트 판 params 에 없을 때
    "STORE_INPUT": False,        # 입력 원문 저장. 기본은 해시(input_digest)만
    "PROVIDERS": {"anthropic": {"API_KEY": "…", "BASE_URL": "…"}, "openai": {"API_KEY": "…"}},
}
```

- 용도 `a.b` 의 경로가 없으면 `a` 를 찾는다. 둘 다 없으면 `ai_not_configured`.
- 시스템 점검: 모르는 제공자 `kit_ai.E001`, 경로 모델의 단가 없음 `kit_ai.E002`.

## LlmProvider

`complete(LlmRequest) -> LlmResponse`. HTTP 만(SDK 없음).

| 요청 | `model`, `system`, `messages[{role: user·assistant, content}]`, `max_tokens`, `temperature`, `tools[{name, description, input_schema}]`, `response_schema` |
|---|---|
| 응답 | `text`, `json`(response_schema 가 있을 때), `tool_calls[{id, name, input}]`, `usage{in, out, cached}`, `model`, `latency_ms`, `refused` |

- `usage.in` 은 캐시에서 읽지 않은 입력, `cached` 는 캐시에서 읽은 입력. openai 는 `prompt_tokens − cached_tokens` 를 `in` 으로.
- JSON 출력: 어댑터가 스키마를 시스템 지시 끝에 붙이고 답을 JSON 으로 읽는다(코드 울타리는 걷는다). 못 읽으면 응답이 온 오류.
- 거절: anthropic `stop_reason=refusal`, openai `message.refusal` → `refused=true`(오류 아님, 상태 `refused`).
- 오류: HTTP 4xx·5xx 나 본문을 못 읽음 → 「응답 온 오류」(usage 가 있으면 그만큼 과금). 연결 실패·시간 초과 → 「응답 없는 오류」(최대 비용으로 과금).

| 어댑터 | 요청 |
|---|---|
| `anthropic` | `POST {BASE_URL}/v1/messages`, 헤더 `x-api-key`, `anthropic-version: 2023-06-01`. 본문 `model`·`max_tokens`·`system`·`messages`·`temperature`·`tools` |
| `openai` | `POST {BASE_URL}/v1/chat/completions`, `Authorization: Bearer`. `system` 은 첫 메시지(`role=system`), `max_completion_tokens` |
| `fake` | 외부 없음. 답은 `[fake] ` + 마지막 메시지 앞 120자, usage 는 글자 수. 시험은 정한 답·오류를 차례로 줄 수 있다 |

응답 고정본(문서 예시 모양): `spec/vectors/ai/recorded/{anthropic,openai}/`. 시험은 가짜 HTTP 로 재생만 한다(실호출은 L04).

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

## AiRun

`id`(ULID), `tenant`, `purpose`, `prompt_version`, `provider`, `model`, `input_ref`(대상), `input_digest`(sha256(system + 빈 줄 두 개 + 렌더한 입력)), `input_text`(STORE_INPUT 일 때만), `output{text, model, json?, tool_calls?}`, `usage{in, out, cached}`, `cost_krw`, `reserved_krw`, `month`, `latency_ms`, `status`, `error`, `principal`(내부 사용자 id, 없으면 `iss sub`), `principal_kind`, `fallback_from`, `created_at`, `settled_at`.

| 상태 | 뜻 |
|---|---|
| `pending` | 예약하고 호출 중(정산 전) |
| `ok` | 답을 받아 정산 |
| `refused` | 모델이 거절. 받은 usage 로 정산 |
| `error` | 제공자 오류, 또는 15분 넘게 정산되지 않아 워커가 확정(`error` 가 `unsettled: …`) |
| `budget_exceeded` | 예약이 한도를 넘어 호출하지 않음(비용 0) |

## 비용

- 원화 비용 = (in × 입력 단가 + out × 출력 단가 + cached × 캐시 단가) ÷ 100만 × `KRW_PER_USD`, 0.0001원 단위 올림. 캐시 단가가 없으면 입력 단가.
- 예약액(최대 비용) = 입력 추정 × 입력 단가 + `max_tokens` × 출력 단가. 입력 추정 = (system + 메시지 + 스키마·도구 글자)의 UTF-8 바이트 ÷ 2, 올림(한글 한 자 1.5, 영문 한 자 0.5 토큰으로 넉넉히).
- 예약: `AiBudget(tenant, month)` 행을 `SELECT … FOR UPDATE` 로 잠그고 `spent + reserved + 예약액 > 한도` 면 `budget_exceeded`(호출 0), 아니면 `reserved += 예약액`. 달은 `BUDGET_TZ` 달력 월(`YYYY-MM`).
- 정산: 같은 행을 잠그고 `settled_at IS NULL` 인 실행만 조건부로 끝낸다(두 번 정산 없음) — `reserved −= 예약액`, `spent += 실제 비용`. 월 경계를 넘긴 호출도 예약한 달(`AiRun.month`)에 정산.
- 실패: 응답 온 오류는 받은 usage 만큼(없으면 0), 응답 없는 오류는 예약액 전부.
- 워커 `ai.settle_stale`(5분마다, 테넌트마다): 15분 넘게 `pending` 인 실행을 예약액으로 확정(`error`, `unsettled`). 호출 중 프로세스가 죽은 경우다.
- 벡터: `spec/vectors/ai/cost.json`.

## 흐름

`run(principal, purpose, variables=…, input_ref=…, prompt_key=None) -> AiRun`

1. 프롬프트 키(기본은 용도)의 활성 판을 고르고 변수를 넣는다.
2. 용도 경로의 앞 모델부터: 예약 → 호출 → 정산. 한도에 걸리면 거기서 끝(`budget_exceeded`, 대체로 넘어가지 않음).
3. 제공자 오류면 다음 모델로 넘어가 **새로 예약**한다(`fallback_from` 이 앞 실행). 모델마다 한 번.
4. 끝난 실행마다 `ai.run.completed`.

`raise_for(run)`: ok 가 아니면 `ai_budget_exceeded`(429)·`ai_refused`(422)·`ai_unavailable`(503).

개인정보 마스킹 훅은 privacy 모듈(M13, K30) 뒤에 붙는다 — 지금은 입력 원문을 저장하지 않는 것(기본)만.

## HTTP

`path("kit/ai/", include(ai_urls(<요청 → 주체>)))`. 스코프 `ai.read`.

| 길 | 답 |
|---|---|
| `GET runs?purpose=&status=` | `{"data": [실행…]}` 새것부터 50건 |
| `GET budget` | `{"month", "limit_krw", "spent_krw", "reserved_krw"}` 이번 달 |

## 데모

대시보드 `/dashboard`(스코프 `booking.read`) — 오늘(서울) 예약 수(전체·요청·확정·취소)와 수강생 수, 「요약 만들기」 버튼(`POST /dashboard/summary`)이 `summary.daily` 를 `fake` 제공자로 부른다. 한도를 넘으면 같은 화면에 429 와 `ai_budget_exceeded`. 실행 기록·예산은 원장(`ai.read`)만. 시나리오 시험 `example/tests/test_dashboard_ai.py`.
