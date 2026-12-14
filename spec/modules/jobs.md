# jobs — 예약 작업 (M12, `kit_jobs`)

주기 작업(`periodic`)과 일회성 호출(`schedule_at`). 코어 워커(`kit_worker`) 한 바퀴에 붙어 돈다 — Redis·Celery 없이 DB 만.

## 선언

```python
@periodic("booking.expire_unpaid", cron="0 2 * * *", tz="Asia/Seoul",
          missed="run_once", timeout=600, scope="tenant", retries=0)
def expire_unpaid(run: JobContext) -> object: ...
```

| 인자 | 기본 | 뜻 |
|---|---|---|
| `key` | — | 작업 이름. 겹치면 등록 오류 |
| `cron` | `0 2 * * *` | 5칸 식(아래 「cron」) |
| `tz` | `Asia/Seoul` | 식을 읽는 벽시계 |
| `missed` | `run_once` | 놓친 회차 정책(아래) |
| `timeout` | 600 | 초. 넘기면 `timeout` 으로 기록 |
| `scope` | `tenant` | `tenant`: 회차마다 `active` 테넌트마다 하위 실행. `global`: 테넌트 문맥 없이 한 번. 단일 테넌시의 `tenant` 는 기본 테넌트 하나 |
| `retries` | 0 | 본문 오류·임대 만료 뒤 다시 도는 횟수 |

- 앱마다 `jobs.py` 에 두면 `kit_jobs` 가 시작할 때 찾아 등록한다.
- 본문은 `JobContext(key, tenant, scheduled_for, attempt)` 를 받고, 돌려준 값의 문자열이 `JobRun.output` 이 된다.
- **본문은 다시 돌아도 같은 결과여야 한다**(멱등 의무). 기준 시각은 지금이 아니라 `scheduled_for`. 외부 효과에는 `run.idempotency_key` = `job:<key>:<tenant_id 또는 *>:<scheduled_for ISO>` 를 넘긴다(core.md 「외부 효과」).

## cron

`분 시 일 월 요일`. 칸마다 `*`, 수, 범위 `a-b`, 목록 `a,b`, 간격 `*/n`·`a-b/n`·`a/n`(a 부터 끝까지). 요일 0–7(0·7 일요일). 일·요일 칸이 둘 다 `*` 가 아니면 둘 중 하나만 맞아도 된다. 이름(`MON`·`JAN`)·`?`·`L` 은 받지 않는다. 틀린 식은 `invalid_args`(`fields.cron`). 벡터 `vectors/jobs/cron.json`.

## JobRun

| 필드 | 내용 |
|---|---|
| `key` | 작업 key |
| `tenant` | 하위 실행의 테넌트. 부모·global 은 null |
| `run_slot` | NOT NULL. 하위 `t:<tenant_id>`, 부모·global `*` |
| `parent` | 하위 실행이면 부모 회차 |
| `scheduled_for` | 회차 시각(UTC) |
| `status` | `pending`·`running`·`ok`·`failed`·`timeout`·`skipped` |
| `attempts` | 집힌 횟수 |
| `locked_until` | 임대 끝. `pending` 이면 재시도 대기 끝 |
| `started_at`·`finished_at`·`error`·`output` | 처음 집힌 때·끝난 때·오류·요약(각 2,000자) |

유일 제약은 조건 없는 `(key, run_slot, scheduled_for)` 하나다. `run_slot` 에 NULL 이 없어 부모·global·하위가 모두 같은 제약으로 막힌다. 부분 유일 색인은 MySQL 에서 무시되므로 쓰지 않는다.

### 전이표 `jobs.runner.RUNS`

| 상태(분류) | `pending`(open)·`running`(leased)·`ok`·`skipped`(done)·`failed`·`timeout`(failed) |
|---|---|
| 생성 | `pending`·`skipped`(놓친 회차) — `create_run` 이 `check_initial` |

| 간선 | 출발 → 도착 | 쓰는 자리 · guard |
|---|---|---|
| `start` | `pending`(재시도 대기 끝)·`running`(임대 끝) → `running` | `claim` — 잠금 조회로 읽은 상태·`attempts`. `attempts+1`·임대·`started_at` 을 함께 쓴다 |
| `retry` | `running` → `pending` | `_again` — 주인 표지 `attempts=<집은 때>` |
| `ok`·`fail`·`timeout` | `running` → 끝 | `_finish` — 주인 표지 |
| `release`·`lapse` | `running` → `pending`·`running` | `runner.release`(종료 신호, spec/modules/core.md 「종료 신호」) — guard 주인 표지 + 임대 있음(`locked_until IS NOT NULL`). `release` 는 시작하지 않은 `pending` 출신(`attempts-1`·임대 비움), `lapse` 는 임대만 끝낸다(다시 집힌 출신은 `attempts-1`, 본문에 들어갔으면 `attempts` 그대로) |
| `close_ok`·`close_failed` | 무임대(`locked_until IS NULL`) `running` → `ok`·`failed` | `settle`(부모 집계) |

부모의 무임대 대기(`_fan_out` 의 `locked_until=null`)는 상태 쓰기가 아니다(임대 칸). 예약 호출 취소는 Outbox 간선 `cancel` 이다(spec/modules/core.md). 벡터 [`vectors/jobs/transitions.json`](../vectors/jobs/transitions.json).

## 실행 (워커 한 바퀴)

1. **계획**: 작업마다 지금까지 온 가장 늦은 회차를 구한다. 그 회차 이상의 부모·global 행이 이미 있으면 넘어간다. 없으면 `INSERT` — 유일 위반이면 다른 워커가 만든 것으로 보고 넘어간다.
   - 놓친 회차(워커가 멈춰 있던 동안)는 몇 개든 **가장 늦은 회차 하나**로 모은다. 처음 등록된 작업도 가장 늦은 회차 하나를 놓친 것으로 본다.
   - `missed="skip"`: 그 회차를 5분(`MISSED_GRACE`) 넘게 늦게 알아챘으면 돌지 않고 `skipped`(`output=missed`) 행만 남긴다.
2. **집기**: `pending`(재시도 대기 끝)과 임대가 끝난 `running` 을 `SELECT … FOR UPDATE SKIP LOCKED` 로 집는다. `running`·`attempts+1`·임대(`timeout + 60초`, 부모 행은 60초)를 걸고 커밋한 뒤 돈다.
3. **실행**
   - 테넌트 작업의 부모 행: `active` 테넌트마다 하위 행을 `INSERT`(유일 위반은 넘김)하고 임대를 푼다(`running`·`locked_until=null` = 집계 대기). 다시 집혀도 같은 결과다.
   - 하위·global 행: 본문을 돈다(하위는 `with_tenant`). 한 테넌트의 실패가 다른 테넌트를 막지 않는다.
     - 끝: 걸린 시간 > `timeout` 이면 `timeout`(output 유지), 아니면 `ok`.
     - 본문 예외: `attempts < retries+1` 이면 `pending`·1분 뒤 재시도, 아니면 `failed`(`error="<예외 이름>: <메시지>"`).
     - 다시 집힌(임대가 끝난) 행: 앞 워커가 죽었거나 멈췄다. `attempts > retries+1` 이면 돌지 않고 `timeout`(「임대 만료」), 아니면 다시 돈다.
   - 본문 직전에 임대를 다시 확인·연장한다 — 본문 있는 등록 작업은 `now + timeout + 60초`, 부모(테넌트 전체)·미등록 작업은 여유 `now + 60초` 만(`runner._lease_length`, 집을 때와 같은 길이). 확인이 실패하면 돌지 않는다. 묶음에서 아직 차례가 오지 않은 행의 임대도 차례마다 이어 준다.
   - 결과 기록은 **조건부**(`status=running AND attempts=<집은 때 값> AND locked_until >= now`, `now` 는 쓰는 순간). 임대가 끝난 뒤 늦게 끝난 워커의 기록은 — 다시 집혔든 아니든 — 버린다(E2 #81).
   - 종료 신호(`kit_worker` 의 SIGTERM, spec/modules/core.md 「종료 신호」): 새 회차를 집지 않고, 집어 두고 시작하지 않은 회차는 `attempts-1` 로 놓아 바로 집히게 한다. 본문에 들어간 회차는 시간(기본 7초)이 지나면 끊고 임대만 끝낸다(`lapse`) — 임대 만료와 같으니 다음 워커가 바로 집어 다시 돈다. `retries=0`(기본)인 작업이 끊기면 다음 집기에 `attempts > retries+1` 이라 돌지 않고 `timeout` 이 된다 — 배포 중에 끊길 수 있는 작업은 `retries ≥ 1` 로 두고 본문을 멱등으로 짠다. 끝 상태를 기록한 뒤의 운영 알림·`jobs.run.failed` 사건은 시간(7초) 뒤 1초(`GRACE`)까지만 돌고 끊긴다 — 끊겨도 끝 상태는 그대로이고 회차를 놓거나 다시 돌리지 않으며, 빠진 알림은 로그에 남는다.
4. **집계**: 하위가 모두 끝난 부모를 닫는다 — 하위에 `failed`·`timeout` 이 있으면 `failed`(`error="하위 실패 n건"`), 아니면 `ok`. `output` 은 하위 상태별 수(`failed=1 ok=2`, 테넌트가 없으면 `tenants=0`).

`failed`·`timeout` 으로 끝난 하위·global 행은 이벤트 `jobs.run.failed` 를 보내고 `sandcorp_kit.ops` 에 ERROR 를 남긴다(부모 집계는 보내지 않음).

## 일회성 — `schedule_at`

| 함수 | 뜻 |
|---|---|
| `@task` | `schedule_at` 으로 부를 수 있게 등록. 등록 안 된 경로는 쌓을 때 `LookupError`, 워커는 `dead`(DB 문자열로 아무 함수나 부르지 않는다) |
| `schedule_at(func, at, args, key=None)` | Outbox topic `jobs.call` 행을 **호출자 트랜잭션 안에서** 쓴다(롤백되면 없음). 테넌트는 지금 문맥. `args` 는 JSON, 키워드로 풀어 넘긴다. 같은 `key` 는 한 번만(기본 `call:<경로>:<ULID>`) |
| `pending(prefix)` | 지금 테넌트의 아직 집히지 않은 호출 중 key 가 `prefix` 로 시작하는 것 |
| `cancel(row)` | 집히기 전이면 `done`·`last_error="cancelled"`. 아니면 409 `call_not_queued` |
| `reschedule(row, at)` | 집히기 전이면 시각을 바꾼다. 아니면 409 `call_not_queued` |

시각이 되면 워커가 행의 테넌트 문맥에서 부른다. 함수 예외는 Outbox 재시도 간격대로 다시(`dead` 까지). 임대가 끝난 행은 다시 부른다(`lookup = NOT_FOUND`) — 함수도 멱등이어야 한다.

## 운영

`manage.py kit_jobs`

- `list` — key·cron·tz·scope·다음 회차
- `run <key>` — 지금 시각(초 단위)의 회차를 만들어 이 프로세스에서 끝까지 돈다
- `history [key] [--limit 20]` — 최근 부모·global 회차

## 데모

- `booking.expire_unpaid`(매일 02:00 서울, 테넌트마다): 신청 뒤 2일 넘게 확정되지 않은 `requested` 예약을 `expired` 로 바꾼다. 기준 시각은 `scheduled_for - 2일`.
- 수업 전날 알림: 확정 + 시간 있음 → `schedule_at(send_class_reminder, 시작-24시간, {booking_id, starts_at})`. 시간 변경·취소·만료면 쌓인 호출을 취소하고 새로 쌓는다. 부를 때 예약 상태·시간을 다시 보고, 알림 멱등 키(`booking.reminder|<id>|<starts_at>`)로 1통. 알림 호출이 거부로 `dead` 가 되면 원인을 고친 뒤 `kit_outbox requeue <id>` 로 다시 보낸다.
- `mcp.purge_confirm_tokens`(global, 매일 03:30 서울): 쓴 confirm_token 기록 정리(mcp.md).
- `sheets.purge_imports`(tenant, 매일 03:40 서울): 보관 기간 지난 가져오기 원본 지우기(sheets.md 「보관」).
- `ai.proposals`(tenant, 매분, 놓치면 건너뜀): 승인 큐 만료 표시, 남은 승인 실행, 임대가 끝난 실행을 같은 멱등 키로 다시(ai.md 「승인 큐」).
- `ai.rules`(tenant, 매분, 놓치면 건너뜀): 자동화 규칙 걸림 처리 — AI 실행 → 제안 → auto 면 실행(ai.md 「자동화 규칙」).
