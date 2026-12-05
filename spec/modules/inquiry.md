# inquiry — 문의함 (M16, `kit_inquiry`)

공개 사이트의 문의를 익명 또는 회원이 접수하면 이름·이메일·전화·본문을 봉인해 저장하고, 직원이 관리 목록에서 마스킹 값으로 본다. HTTP 규약: [`openapi/inquiry.yaml`](../openapi/inquiry.yaml). 전이표 벡터: [`vectors/inquiry/transitions.json`](../vectors/inquiry/transitions.json).

필요한 앱: `kit_privacy`·`kit_perm`·`kit_audit`(하나라도 없으면 시스템 점검 `kit_inquiry.E001`).

## Inquiry

모두 `TenantScoped`. 기본 키는 ULID.

| 필드 | 내용 |
|---|---|
| `submitter_sub` | 회원이면 주체 `sub`, 익명이면 빈 문자열(회원 모델 FK 없음) |
| `name`·`email`·`phone`·`body` | `EncryptedField(on_failure="unreadable")` — 처음부터 봉인(`enc1:…`). 풀 수 없으면(키를 운영 묶음에서 뺐다) 오류 대신 `Unreadable`: 목록은 그 칸만 표지 `[unreadable]`, 다시 저장해도 암호문 그대로, `reveal` 은 `NeedsHuman`([privacy.md 「복호 실패 견딤」](privacy.md)). 빈 값은 봉인하지 않는다 |
| `kind` | 설정 `INQUIRY["KINDS"]` 의 값 |
| `status` | `open`·`answered`·`closed` |
| `received_at` | 접수 시각(UTC) |

`FieldRule`: `name`·`email`·`phone` 은 `read_scope="inquiry.read_contact"` + `pii=name·email·phone`, `body` 는 `pii=text`(통째 `***`, [privacy.md](privacy.md) 「표시와 훅」).

## 상태

| 간선 | 출발 → 도착 |
|---|---|
| `answer` | `open` → `answered` |
| `close` | `open`·`answered` → `closed` |

`kinds`: OPEN = `open`·`answered`, DONE = `closed`. 끝 상태에서 나가는 간선은 없다. 접수는 `open` 으로만 시작한다(`check_initial`). 순수 함수 `can(status, edge)`. 간선의 서비스 연결(`answer`·`close`)은 뒤 티켓이다.

## 접수

`submit(submission, *, ip, principal=None)` 한 곳이 모든 접수의 입구다. ① 바깥 `atomic` 안이면 `KitConfigError` → ② IP 시도 셈(자동 커밋, 한도를 넘으면 `RateLimited`) → ③ honeypot 이 차 있으면 저장 없이 `None` → ④ 검증 → 봉인 저장 → 감사 `inquiry.submitted` 를 한 트랜잭션으로. 감사에는 id·`kind` 만 싣고 값 diff 는 남기지 않는다. 접수가 없었으면(honeypot) 반환은 `None` 이고 호출자는 정상과 같은 응답을 준다. `ip` 는 필수(빈 값은 `unknown` 한 칸).

| 입력 | 규칙 | 틀리면 `Rejected.fields` |
|---|---|---|
| `name` | 앞뒤 공백 제거, 1–100자 | `required` · `too_long` |
| `email` | 소문자·공백 제거, `a@b.c` 꼴, 254자 이하 | `invalid` |
| `phone` | `core.phone.parse(...).canonical` 로 저장 | `invalid` |
| `email`·`phone` | 둘 중 하나는 있어야 한다 | 둘 다 `required` |
| `body` | 앞뒤 공백 제거, 1–`BODY_MAX`자(기본 4000), **봉인 전 평문 길이** | `required` · `too_long` |
| `kind` | 비면 선언한 첫째(선언이 없으면 `general`), 선언한 값만 | `invalid` |

틀린 칸은 모두 모아 한 번에 돌려준다.

설정(`SANDCORP_KIT["INQUIRY"]`): `KINDS`(기본 `["general"]`), `BODY_MAX`(기본 4000), `HONEYPOT_FIELD`(기본 `website`), `LIMIT`(아래).

## 스팸 제한

honeypot + IP 제한. 키트는 일반 rate limit 도구를 두지 않는다 — 이 절은 문의 접수 전용이다.

- **honeypot**: `HONEYPOT_FIELD` 이름의 입력이 비어 있지 않으면(값이 무엇이든) 사람이 아니다. 저장·감사·알림 없이 정상과 같은 응답(201 `{"status": "received"}`)을 주고, 입력 오류도 알리지 않으며, 시도 횟수에는 센다. 빈 문자열은 찬 것이 아니다.
- **IP 제한**: `SubmitAttempt`(`TenantScoped`; `key` = `<IP 해시>:<창 번호>`, 테넌트와 함께 유일 · `count` · `expires_at`)에 창마다 한 행. ① INSERT(유일 충돌이면 무시 — 자기 문장 하나로 끝낸다) ② `UPDATE … count = count + 1` ③ 올린 뒤 값을 읽음(원자 증가 — 프로세스가 여럿이어도 같은 DB 를 센다). ①을 ②③과 한 트랜잭션에 묶지 않는다: MySQL(REPEATABLE READ)에서 충돌한 요청들이 공유 잠금을 쥔 채 배타 잠금을 기다려 교착(1213)한다. 창 번호 = 시각(초) ÷ `WINDOW`, 만료 = 창 두 개 뒤. 한 IP 의 이번 창 횟수가 `MAX` 를 넘으면 `RateLimited`(`Transient`, HTTP 429 `rate_limited`, `Retry-After` = 창이 끝날 때까지 초). 다른 IP·다른 테넌트는 영향이 없고 창이 지나면 다시 허용한다.
- **설정** `INQUIRY["LIMIT"] = {"WINDOW": 900, "MAX": 5}`(기본 15분 5회). `ALLOW_ATOMIC`(기본 `False`)은 시험 설정에서만 켠다 — `TESTING` 이 아닌데 켜져 있으면 `kit_inquiry.E003`. `WINDOW`·`MAX` 가 1 이상의 정수가 아니면 `kit_inquiry.E002`.
- **IP 해석**은 audit 의 규칙(`audit.ip.client_ip`, `AUDIT["TRUSTED_PROXIES"]` 밖에서 온 `X-Forwarded-For` 는 믿지 않는다)을 그대로 쓴다 — 제한용으로 따로 해석하지 않는다.
- **원본 IP 는 어디에도 없다**: 키는 IP 의 HMAC(`SECRET_KEY` + 고정 문자열) 24자이고, `SubmitAttempt`·모듈의 로그·오류에는 해시만 있다. 접수 감사 `inquiry.submitted` 에 실리는 IP 는 audit `IP_STORAGE`(기본 `raw`)를 **그대로 따른다** — 원본을 남기지 않으려면 앱이 `IP_STORAGE` 를 `hash`·`truncate`·`omit` 로 둔다(모듈이 감사 설정을 덮지 않는다).
- **트랜잭션 경계**: 시도는 입력 오류로 접수가 롤백돼도 남아야 하므로 접수 트랜잭션보다 먼저 자동 커밋으로 센다. 그래서 `submit` 은 **바깥 `atomic` 안에서 부를 수 없다** — `connection.in_atomic_block` 이면 시도를 늘리기 전에 `KitConfigError`. 공개 HTTP 뷰는 `non_atomic_requests` 라 `ATOMIC_REQUESTS=True` 앱에서도 429 가 시도를 되돌리지 않는다. 시험은 TestCase 의 바깥 `atomic` 때문에 `ALLOW_ATOMIC=True` 로 돌고, 감지·롤백 시험만 `transaction=True` 로 `False` 에서 돈다.
- 만료한 행은 주기 작업 `inquiry.attempts.purge`(M12, 테넌트별, 매일)가 지운다.
- 공개 데모의 쓰기 한도(`public/limits.py`)는 전역 표라 그대로 예제에 둔다. 예제의 `public.errors.RateLimited` 는 같은 code 를 두 클래스가 선언할 수 없어(`kit_core.E101`) 이 모듈의 `RateLimited` 의 하위로 둔다(응답은 그대로).

## HTTP

| 길 | 뜻 |
|---|---|
| `POST /kit/inquiry/submit/` | 접수. 익명 허용. 본문 JSON `{name, email?, phone?, body, kind?, <honeypot>?}`(모르는 키 `not_allowed`, 문자열 아닌 값 `invalid` — 400; honeypot 이 차 있으면 입력 검사 없이 201). 201 `{"status": "received"}` — 접수 번호를 주지 않는다. 한 IP 가 창 안 한도를 넘으면 429 `rate_limited` + `Retry-After` |
| `GET /kit/inquiry/` | 관리 목록(`ListSpec`) |

- **CSRF**: 세션 쿠키가 실린 요청은 CSRF 경계를 지나고 못 지나면 403 `csrf_failed`. 쿠키 없는 익명 요청은 검사할 것이 없다.
- 다중 테넌트에서 테넌트 문맥이 없으면 400.

## 목록과 권한

| 스코프 | 뜻 |
|---|---|
| `inquiry.read` | 목록. 없으면 403(로그인이 없으면 401). `name`·`email`·`phone` 필드는 없다. 본문은 마스킹 값 |
| `inquiry.read_contact` | 이름·이메일·전화의 **마스킹한** 값. 없으면 그 필드가 출력·검색·필터·정렬 모두에서 빠진다 |

- 필터: `kind`(`exact`·`in`)·`status`(`exact`·`in`)·`received_at`(`gte`·`lte`)·`submitter_sub`(`exact`). 정렬: `received_at`·`kind`·`status`, 기본 `-received_at`.
- 봉인 열(이름·이메일·전화·본문)로 필터·정렬하면 400 `invalid_filter`, 본문 검색 `q` 도 400(빈 결과가 아니다).
- 목록 조회는 `AccessLog` 에 `view` 한 줄(건수)을 남긴다. 다른 테넌트의 문의는 보이지 않는다.

## 오류

입력 `Rejected` / 스코프 없음·세션 CSRF 실패 `NotPermitted` / 틀린 질의 `InvalidFilter`(400) / 틀린 본문 `InvalidArgs` / 접수 한도 `RateLimited`(`Transient` 갈래, 429 `rate_limited`, `Retry-After`) / 바깥 `atomic` 안 `submit` 은 설정 오류 `KitConfigError`(응답은 500 `internal_error`).

## 이 판에 없는 것

접수 사건, `answer`·`close`·답장의 서비스·HTTP, 알림, 보관, admin, 앱 이전은 뒤 티켓이다.
