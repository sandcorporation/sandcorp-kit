# inquiry — 문의함 (M16, `kit_inquiry`)

공개 사이트의 문의를 익명 또는 회원이 접수하면 이름·이메일·전화·연락처 원문·본문을 봉인해 저장하고, 직원이 관리 목록에서 마스킹 값으로 본다. HTTP 규약: [`openapi/inquiry.yaml`](../openapi/inquiry.yaml). 전이표 벡터: [`vectors/inquiry/transitions.json`](../vectors/inquiry/transitions.json).

필요한 앱: `kit_privacy`·`kit_perm`·`kit_audit`(하나라도 없으면 시스템 점검 `kit_inquiry.E001`). 메일 답장·접수 알림은 `kit_notify` 가 있어야 한다(`REPLY_TEMPLATE`·`NOTIFY` 를 설정했는데 앱이 없으면 `kit_inquiry.E004`, 없이 `reply` 를 부르면 501).

## Inquiry

모두 `TenantScoped`. 기본 키는 ULID.

| 필드 | 내용 |
|---|---|
| `submitter_sub` | 회원이면 주체 `sub`, 익명이면 빈 문자열(회원 모델 FK 없음) |
| `name`·`email`·`phone`·`contact`·`body` | `EncryptedField(on_failure="unreadable")` — 처음부터 봉인(`enc1:…`). 풀 수 없으면(키를 운영 묶음에서 뺐다) 오류 대신 `Unreadable`: 목록은 그 칸만 표지 `[unreadable]`, 다시 저장해도 암호문 그대로, `reveal` 은 `NeedsHuman`([privacy.md 「복호 실패 견딤」](privacy.md)). 빈 값은 봉인하지 않는다 |
| `kind` | 설정 `INQUIRY["KINDS"]` 의 값 |
| `status` | `open`·`answered`·`closed` |
| `received_at` | 접수 시각(UTC) |
| `answered_at`·`closed_at` | 처리 표시·닫은 시각(UTC, 없으면 null) |
| `handled_by` | 처리 표시한 주체 `sub`(처리 전·답 없이 닫은 문의는 빈 문자열) |
| `reply_message_id` | 지금 이 문의의 답장 메일(notify `Message` id, 없으면 null). 외래 키가 아니라 정수 — `reply` 만 쓴다(재전송이면 새 메일로 바뀐다) |
| `external_ref` | 앱 이전으로 들어온 행의 옛 행 번호(문자열 1–191자). 접수한 행은 null. **(테넌트, `external_ref`) 유일**(DB 제약 `kit_inquiry_external_ref` — null 은 겹치지 않는다) |

`FieldRule`: `name`·`email`·`phone` 은 `read_scope="inquiry.read_contact"` + `pii=name·email·phone`, `contact`(연락처 원문 — 이메일·전화로 쓸 수 없는 자유 글, 0.9.1) 는 `read_scope="inquiry.read_contact"` + `pii=text` + `reveal_reason`, `body` 는 `pii=text`(통째 `***`, [privacy.md](privacy.md) 「표시와 훅」).

## 상태

| 간선 | 출발 → 도착 |
|---|---|
| `answer` | `open` → `answered` |
| `close` | `open`·`answered` → `closed` |

`kinds`: OPEN = `open`·`answered`, DONE = `closed`. 끝 상태에서 나가는 간선은 없다. 접수는 `open` 으로만 시작한다(`check_initial`). 순수 함수 `can(status, edge)`. 서비스 연결은 아래 「처리」.

## 처리

`answer(principal, inquiry_id)`·`close(principal, inquiry_id)` — 스코프 `inquiry.handle`(없으면 403, 거부는 보안 기록). 전이표 조건부 UPDATE 하나가 한 행을 한 번만 바꾼다(`answer`: `status`·`answered_at`·`handled_by`, `close`: `status`·`closed_at` — 닫기는 `handled_by` 를 건드리지 않는다). 같은 트랜잭션에 ① 감사 `inquiry.answered`·`inquiry.closed`(id·`kind` 만) ② 접속기록 `update` 한 줄(`detail={"edge": …}`, 원문 없음) ③ 사건(아래)을 쓴다. 없는 문의·다른 테넌트의 문의는 `NotFound`(상태를 드러내지 않는다), 그 간선을 쓸 수 없는 상태(이미 답했거나 닫힘)는 `IllegalTransition`(`Conflict`, 409 `illegal_transition`)이고 거부된 시도는 사건·감사·접속기록을 남기지 않는다.

- `answer` 뒤 `close` 는 정상 흐름이라 연속 성공이다. 두 연결이 같은 행에 `answer`·`close` 를 겹치면 (a) 둘 다 성공 또는 (b) `close` 성공 + `answer` `Conflict` 둘 중 하나이고 최종은 `closed`, 같은 간선이 두 번 성공하거나 둘 다 `Conflict` 인 일은 없다(version guard 없음).
- 처리 표시는 메일이 나갔다는 뜻이 아니다. 메일을 보내는 처리는 아래 「답장」.

## 답장

`reply(principal, inquiry_id, body, *, idempotency_key)` — 스코프 `inquiry.handle`. 문의의 이메일로 메일 한 통(M6 notify)을 쌓고(**이메일이 없는 문의 — 연락처 원문만 있는 문의 — 는 `Rejected(fields={"email": ["required"]})`, 메일·상태 변화 없음**. 관리 화면은 답장 단추 대신 원문 열람(사유 필수)을 보인다) `open → answered` 를 **한 트랜잭션**으로 쓴다. 설정 `INQUIRY["REPLY_TEMPLATE"]`(notify 템플릿 키, 변수 `body`·`id`). 반환은 `Replied(inquiry, message)`.

**멱등 키.** 호출자 키(1–100자, 필수)에서 notify 키 `inquiry.reply:<문의 id>:<호출자 키>` 를 만든다 — 같은 외부 키를 다른 문의에 써도 서로의 `Message` 를 돌려받지 않는다. 순서는 ① 권한·입력 ② **완료 기록을 상태 검사보다 먼저** 본다: 그 notify 키의 `Message` 가 이미 있고 테넌트·`related`(이 문의)·수신자·`vars`(`id`·`body`)가 맞으면 앞 `Message` 를 그대로 돌려준다 — 커밋 직후 응답이 사라진 뒤의 같은 재호출은 문의가 이미 `answered`(나중엔 `closed`)여도 `Conflict` 가 아니고 메일·전이·감사·사건은 늘지 않는다. 결속이 어긋나면(모듈 밖이 같은 키를 다른 `related` 로 먼저 썼거나, 같은 키에 다른 본문·바뀐 수신자) `IdempotencyConflict`(`Conflict`, 409 `idempotency_conflict`)이고 메일·전이는 0이다 ③ 없을 때만 상태를 본다.

| 문의 상태 | 이 키가 새것일 때 |
|---|---|
| `open` | 첫 답장 — 메일 1통 + `answer` 간선(`answered_at`·`handled_by`·`reply_message_id` 를 같은 UPDATE 로) |
| `answered` | 앞 메일(`reply_message_id`)이 `failed`·`cancelled` 면 **재전송** — 새 메일 1통, `reply_message_id` 만 새 메일로 바뀐다(옛 `Message` 는 남는다, 상태 전이·`answered` 사건 없음). `unknown` 이면 `NeedsHuman`(메일 0, notify 의 사람 확인으로 가린 뒤 다시). `queued`·`sending`·`accepted`·`delivered` 면 `IllegalTransition`(`Conflict`). 메일 없이 `answer` 만 된 문의도 `IllegalTransition` |
| `closed` | `IllegalTransition`(`Conflict`) |

이메일이 없으면 `Rejected`(`fields.email=["required"]`, 상태 그대로 — `answer` 만 된다), 복호 실패한 이메일은 `NeedsHuman`(메일 0). 템플릿이 없으면 `KitConfigError`. `REPLY_TEMPLATE` 가 없으면 `KitConfigError`, notify 모듈이 없으면 `FeatureUnavailable`(501) — `answer`·`close` 는 그대로 된다.

**경합.** 메일(`Message`·Outbox)과 조건부 UPDATE 는 한 savepoint 안이다. UPDATE 가 0행이면(그 사이 `close` 가 먼저 커밋됐거나 다른 키의 `reply` 가 먼저 `reply_message_id` 를 바꿨다) savepoint 를 롤백해 **이번 호출의 `Message`·Outbox 를 지운 뒤** 문의를 다시 읽는다 — 이미 성공한 같은 키의 호출이면 그 결과를, 아니면 지금 상태로 `IllegalTransition`(`Conflict`). 그래서 ⓐ `reply` 대 `close` 는 close 가 먼저면 `reply` `Conflict`·커밋된 답장 메일 0·`reply_message_id` 비어 있음, `reply` 가 먼저면 메일 1통 + `close` 성공 ⓑ 다른 키의 `reply` 둘은 하나만 성공하고 `related` 가 걸린 답장 `Message` 는 정확히 1건(패자 키의 `Message`·Outbox 는 없다) ⓒ 실패한 메일의 동시 재전송(다른 새 키)도 하나만 성공하고 새 `Message` 는 승자 1건뿐이다. 경합은 PostgreSQL·MySQL 에서만 약속한다. `reply` 는 트랜잭션 시작에서 **문의 행을 먼저 잠근다**(`FOR UPDATE`) — 같은 문의의 reply·close 가 한 줄로 서고 잠금 순서(문의 → Message)가 하나라 교착이 없다. 잠금 읽기라 MySQL REPEATABLE READ 의 옛 스냅숏이 아니라 커밋된 최신을 읽는다: 같은 키의 겹침은 기다렸다가 완료 기록을 보고 같은 `Message` 를 돌려받고, 다른 키는 `illegal_transition` 이다.

같은 트랜잭션에 감사 `inquiry.replied`(재전송은 `inquiry.reply_resent`, id·`kind` 만), 접속기록 `update` 한 줄(`detail={"edge": "reply", "resend": <재전송인가>}`), 첫 답장이면 사건 `answered` 를 쓴다(재전송은 사건 없음).

**`reply_status`.** 열이 아니라 연결된 `Message` 에서 읽는 파생 값이다 — `none`(답장 메일 없음), `pending`(queued·sending), `sent`(accepted·delivered), `failed`(failed·cancelled), `needs_check`(unknown). 목록 출력에 실리고 `filter[reply_status]`·`filter[reply_status__in]`(쉼표)으로 거른다(`failed` 인 문의를 찾아 새 키로 다시 `reply`). 다른 값은 400 `invalid_filter`.

## 알림

`INQUIRY["NOTIFY"] = {"TEMPLATE": "<notify 템플릿 키>", "TO": ["직원 주소", …], "ADMIN_URL": "https://…/{id}"}` 가 있으면(`TEMPLATE`·`TO` 둘 다 있어야 한다. `ADMIN_URL` 은 선택, `{id}` 자리) 모듈의 구독자 `inquiry.notify`(`received` 구독)가 받는 이마다 notify 한 건을 쌓는다. 설정이 없으면 아무 일도 하지 않는다.

- **개인정보가 없다.** 템플릿 변수는 `id`·`kind`·`received_at`·`url` 뿐이고 구독자는 이름·이메일·전화·본문 열을 읽지도 않는다 — 제목·본문·`vars` 에 접수 필드가 하나도 없다.
- **한 건.** notify 키 `inquiry.notify:<문의 id>:<받는 이 해시>` — 사건을 다시 배달받아도 받는 이마다 알림은 한 건이다. `related` 는 그 문의.
- **실패.** 알림을 쌓지 못한 실패(템플릿 없음 등)는 구독 행이 재시도·`dead` 로 간다 — 접수 행·사건은 그대로이고 접수는 이미 성공했다. 쌓은 알림을 어댑터가 못 보낸 실패는 notify `Message` 가 재시도·`failed` 로 처리한다(구독 행은 끝난다).
- 문의가 이미 지워졌으면(보관 파기) 알릴 것이 없어 끝낸다. notify 앱이 없으면 `KitConfigError`.

## 사건

[events.md 「문의함 사건」](../events.md). 업무 트랜잭션 안에서 `emit` 한다(롤백되면 사건 행도 없다). **payload 는 `{"id": <문의 id>}` 뿐** — 이름·연락처·본문·`kind` 도 봉투에 없다. 앱이 구독자(`subscribers.py`)를 달아 원하는 일(다른 사이트로 전달·채팅 알림)을 하고, 원문이 필요하면 `privacy.reveal`(스코프 + 사유, 접속기록 `reveal`)을 지난다. 같은 사건을 다시 배달받아도 구독자 효과는 한 번이다(`ProcessedEvent`).

## 접수

`submit(submission, *, ip, principal=None)` 한 곳이 모든 접수의 입구다. ① 바깥 `atomic` 안이면 `KitConfigError` → ② IP 시도 셈(자동 커밋, 한도를 넘으면 `RateLimited`) → ③ honeypot 이 차 있으면 저장 없이 `None` → ④ 검증 → 봉인 저장 → 감사 `inquiry.submitted`·사건 `received` 를 한 트랜잭션으로. 감사에는 id·`kind` 만 싣고 값 diff 는 남기지 않는다. 접수가 없었으면(honeypot) 반환은 `None` 이고 호출자는 정상과 같은 응답을 준다. `ip` 는 필수(빈 값은 `unknown` 한 칸).

| 입력 | 규칙 | 틀리면 `Rejected.fields` |
|---|---|---|
| `name` | 앞뒤 공백 제거, 1–100자 | `required` · `too_long` |
| `email` | 소문자·공백 제거, `a@b.c` 꼴, 254자 이하 | `invalid` |
| `phone` | `core.phone.parse(...).canonical` 로 저장 | `invalid` |
| `contact` | 앞뒤 공백 제거, 0–200자(**봉인 전 평문 길이**). 원문 그대로 봉인해 남긴다 | `too_long` |
| `email`·`phone`·`contact` | 셋 중 하나는 있어야 한다. 이메일·전화가 비고 `contact` 만 있으면 그 글 전체를 이메일로, 아니면 전화로 읽어 보고 **읽히면 그 칸도 채운다**(안 읽히면 `contact` 만 저장한다 — 오류가 아니다). 이메일·전화를 따로 주면 `contact` 로 덮어쓰지 않는다. 셋 다 비면 이전 그대로 | 셋 다 비면 `email`·`phone` 둘 다 `required` |
| `body` | 앞뒤 공백 제거, 1–`BODY_MAX`자(기본 4000), **봉인 전 평문 길이** | `required` · `too_long` |
| `kind` | 비면 선언한 첫째(선언이 없으면 `general`), 선언한 값만 | `invalid` |

틀린 칸은 모두 모아 한 번에 돌려준다.

설정(`SANDCORP_KIT["INQUIRY"]`): `KINDS`(기본 `["general"]`), `BODY_MAX`(기본 4000), `HONEYPOT_FIELD`(기본 `website`), `LIMIT`(아래), `REPLY_TEMPLATE`·`NOTIFY`(위 「답장」·「알림」).

## 스팸 제한

honeypot + IP 제한. 키트는 일반 rate limit 도구를 두지 않는다 — 이 절은 문의 접수 전용이다.

- **honeypot**: `HONEYPOT_FIELD` 이름의 입력이 비어 있지 않으면(값이 무엇이든) 사람이 아니다. 저장·감사·알림 없이 정상과 같은 응답(201 `{"status": "received"}`)을 주고, 입력 오류도 알리지 않으며, 시도 횟수에는 센다. 빈 문자열은 찬 것이 아니다.
- **IP 제한**: `SubmitAttempt`(`TenantScoped`; `key` = `<IP 해시>:<창 번호>`, 테넌트와 함께 유일 · `count` · `expires_at`)에 창마다 한 행. ① INSERT(유일 충돌이면 무시 — 자기 문장 하나로 끝낸다) ② `UPDATE … count = count + 1` ③ 올린 뒤 값을 읽음(원자 증가 — 프로세스가 여럿이어도 같은 DB 를 센다). ①을 ②③과 한 트랜잭션에 묶지 않는다: MySQL(REPEATABLE READ)에서 충돌한 요청들이 공유 잠금을 쥔 채 배타 잠금을 기다려 교착(1213)한다. 창 번호 = 시각(초) ÷ `WINDOW`, 만료 = 창 두 개 뒤. 한 IP 의 이번 창 횟수가 `MAX` 를 넘으면 `RateLimited`(`Transient`, HTTP 429 `rate_limited`, `Retry-After` = 창이 끝날 때까지 초). 다른 IP·다른 테넌트는 영향이 없고 창이 지나면 다시 허용한다.
- **설정** `INQUIRY["LIMIT"] = {"WINDOW": 900, "MAX": 5}`(기본 15분 5회). `ALLOW_ATOMIC`(기본 `False`)은 시험 설정에서만 켠다 — `TESTING` 이 아닌데 켜져 있으면 `kit_inquiry.E003`. `WINDOW`·`MAX` 가 1 이상의 정수가 아니면 `kit_inquiry.E002`.
- **IP 해석**은 audit 의 규칙(`audit.ip.client_ip`, `AUDIT["TRUSTED_PROXIES"]` 밖에서 온 `X-Forwarded-For` 는 믿지 않는다)을 그대로 쓴다 — 제한용으로 따로 해석하지 않는다.
- **원본 IP 는 어디에도 없다**: 키는 IP 의 HMAC(`SECRET_KEY` + 고정 문자열) 24자이고, `SubmitAttempt`·모듈의 로그·오류에는 해시만 있다. 접수 감사 `inquiry.submitted` 에 실리는 IP 는 audit `IP_STORAGE`(기본 `raw`)를 **그대로 따른다** — 원본을 남기지 않으려면 앱이 `IP_STORAGE` 를 `hash`·`truncate`·`omit` 로 둔다(모듈이 감사 설정을 덮지 않는다).
- **트랜잭션 경계**: 시도는 입력 오류로 접수가 롤백돼도 남아야 하므로 접수 트랜잭션보다 먼저 자동 커밋으로 센다. 그래서 `submit` 은 **바깥 `atomic` 안에서 부를 수 없다** — `connection.in_atomic_block` 이거나 자동 커밋을 끈 연결(`get_autocommit()` 거짓)이면 시도를 늘리기 전에 `KitConfigError`. 공개 HTTP 뷰는 `non_atomic_requests` 라 `ATOMIC_REQUESTS=True` 앱에서도 429 가 시도를 되돌리지 않는다. 시험은 TestCase 의 바깥 `atomic` 때문에 `ALLOW_ATOMIC=True` 로 돌고, 감지·롤백 시험만 `transaction=True` 로 `False` 에서 돈다.
- 만료한 행은 주기 작업 `inquiry.attempts.purge`(M12, 테넌트별, 매일)가 지운다.
- 공개 데모의 쓰기 한도(`public/limits.py`)는 전역 표라 그대로 예제에 둔다. 예제의 `public.errors.RateLimited` 는 같은 code 를 두 클래스가 선언할 수 없어(`kit_core.E101`) 이 모듈의 `RateLimited` 의 하위로 둔다(응답은 그대로).

## HTTP

`api.add_router("kit/inquiry/", sandcorp_kit.inquiry.http.router(<요청 → 주체>))`(`ninja` extra). `<id>` 로 시작하는 네 길은 끝 빗금이 있어도 되고, 문서(OpenAPI)에는 빗금 없는 길만 싣는다.

| 길 | 뜻 |
|---|---|
| `POST /kit/inquiry/submit/` | 접수. 익명 허용. 본문 JSON `{name, email?, phone?, contact?, body, kind?, <honeypot>?}`(모르는 키 `not_allowed`, 문자열 아닌 값 `invalid` — 400; honeypot 이 차 있으면 입력 검사 없이 201). 201 `{"status": "received"}` — 접수 번호를 주지 않는다. 한 IP 가 창 안 한도를 넘으면 429 `rate_limited` + `Retry-After` |
| `GET /kit/inquiry/` | 관리 목록(`ListSpec`) |
| `GET /kit/inquiry/<id>` | 상세 한 건 — 목록과 같은 필드·마스킹에 `reply_status`. 질의 값은 400 `invalid_filter` · 401 · 403 · 404 |
| `POST /kit/inquiry/<id>/answer` | 처리 표시. 200 `{id, status, answered_at, closed_at, handled_by}`(이름·연락처·본문은 없다) · 401 · 403 · 404 · 409 |
| `POST /kit/inquiry/<id>/close` | 닫기. 응답 같음 |
| `POST /kit/inquiry/<id>/reply` | 메일 답장. 본문 JSON `{body, idempotency_key}`(모르는 키 `not_allowed`·문자열 아닌 값 `invalid` — 400, 빈 값·너무 긴 키 `rejected` 400). 200 `answer` 응답 + `{reply_message_id, reply_status}`(받는 주소·본문은 없다) · 401 · 403 · 404 · 409(`illegal_transition`·`idempotency_conflict`) · 500 `needs_human` · 501(notify 없음) |

- **CSRF**: 세션 쿠키가 실린 요청은 CSRF 경계를 지나고 못 지나면 403 `csrf_failed`. 쿠키 없는 익명 요청은 검사할 것이 없다.
- 다중 테넌트에서 테넌트 문맥이 없으면 400.

## 목록과 권한

| 스코프 | 뜻 |
|---|---|
| `inquiry.read` | 목록. 없으면 403(로그인이 없으면 401). `name`·`email`·`phone`·`contact` 필드는 없다. 본문은 마스킹 값 |
| `inquiry.handle` | `answer`·`close`·`reply`. 없으면 403(로그인이 없으면 401) |
| `inquiry.read_contact` | 이름·이메일·전화·연락처 원문(`contact`, 통째 `***`)의 **마스킹한** 값. 없으면 그 필드가 출력·검색·필터·정렬 모두에서 빠진다 |
| `inquiry.import` | 앱 이전 `import_record`(HTTP 입구 없음 — 서비스·일회 명령). 없으면 403 |

- 필터: `kind`(`exact`·`in`)·`status`(`exact`·`in`)·`received_at`(`gte`·`lte`)·`reply_status`(`exact`·`in`, 파생 값). 출력에는 `reply_status` 가 실린다. 정렬: `received_at`·`kind`·`status`, 기본 `-received_at`.
- 봉인 열(이름·이메일·전화·연락처 원문·본문)로 필터·정렬하면 400 `invalid_filter`, 본문 검색 `q` 도 400(빈 결과가 아니다).
- 목록 조회는 `AccessLog` 에 `view` 한 줄(건수)을 남긴다. 다른 테넌트의 문의는 보이지 않는다. 입구마다 남는 줄은 아래 「열람 기록」.

## 오류

입력 `Rejected` / 없는 문의·다른 테넌트의 문의 `NotFound` / 그 간선을 쓸 수 없는 상태 `IllegalTransition`(`Conflict`) / 같은 notify 키가 다른 대상에 쓰임 `IdempotencyConflict`(`Conflict`, 409 `idempotency_conflict`) / 복호 실패한 이메일·보냈는지 모르는 앞 메일 `NeedsHuman` / notify 없는 `reply` `FeatureUnavailable`(501) / 스코프 없음·세션 CSRF 실패 `NotPermitted` / 틀린 질의 `InvalidFilter`(400) / 틀린 본문 `InvalidArgs` / 접수 한도 `RateLimited`(`Transient` 갈래, 429 `rate_limited`, `Retry-After`) / 바깥 `atomic` 안 `submit` 은 설정 오류 `KitConfigError`(응답은 500 `internal_error`).

## 열람 기록

개인정보가 나가거나 바뀌는 입구마다 `AccessLog`(M13, 해시 사슬)에 한 줄. 원문은 어느 줄에도 없고 `detail` 은 칸 이름·간선 이름뿐이다. 거부된 시도는 열람 기록이 아니라 보안 감사로 남는다.

| 입구 | 줄 |
|---|---|
| HTTP 목록 | `view` — `count` = 보인 행 수, `target_id` 비움, `detail.fields` = 마스킹해 내보낸 칸 |
| HTTP 상세·MCP `get`/처리 도구 | `view` — `count` 1, `target_id` = 문의 id |
| MCP `list` 도구 | `view` — 목록과 같다 |
| 앱 이전 `import_record` | `import` — 가져온 행마다 한 줄, `count` 1, `target_id` = 새 문의 id, `detail` = `{"source": "import_record"}`. 건너뛴 행·거부된 행은 줄이 없다 |
| HTTP·MCP·admin 처리 | `update` — `target_id` = 문의 id, `detail` = `{"edge": "answer"\|"close"\|"reply"}`(서비스 함수가 남긴다) |
| admin 목록·상세 | `view` — 목록은 `count`, 상세는 `target_id`. `detail.fields` 는 그 주체가 보는 칸만 |
| `privacy.reveal` | `reveal` — 칸 이름과 사유(원문 없음). 문의 봉인 열(이름·이메일·전화·연락처 원문·본문)의 열람은 전역 `REQUIRE_REVEAL_REASON` 과 무관하게 사유가 필수(`FieldRule.reveal_reason`, 없으면 `invalid_args`·접속기록 0). 복호 실패는 `NeedsHuman`, 줄 없음 |

공통 상세 입구(`ListSpec.present` → `PiiPolicy.on_read(..., target_id=)`)가 한 곳이라 HTTP·MCP 가 같은 줄을 낸다.

## 관리 화면

Django admin `InquiryAdmin`(`ReadOnlyAdmin` 바탕, `django.contrib.admin` 이 설치된 때만 등록).

- 칸: 종류·상태·접수·처리·닫은 시각·처리자·답장 메일 상태(`reply_status`), 그리고 이름·이메일·전화·연락처 원문·본문의 **마스킹한 표시 칸**(`*_masked`) 뿐이다. 연락처 원문은 `contact_masked` 한 칸이고 `lookup_allowed` 에도 없다. 암호문·원문 칸·검색 칸은 없고, 복호 실패는 표지 `[unreadable]`.
- 거르기: `status`·`kind`·`reply_status`·접수 기간. 정렬 `-received_at`. 봉인 열은 `search_fields`·`list_filter`·`ordering`·액션 어디에도 없다. 내보내기 액션은 없다.
- 액션: `answer_selected`(처리 표시)·`close_selected`(닫기) — 서비스 함수를 불러 감사·접속기록 `update`·사건이 HTTP 와 같다. 이미 처리된 문의는 건너뛰고 건수를 알린다. 추가·수정·삭제·메일 답장은 없다.
- 권한: Django 권한 **그리고** 키트 스코프. 목록·상세 `inquiry.read`, 연락처 칸은 칸마다 `inquiry.read_contact`(없으면 그 칸이 목록·상세에서 빠진다), 액션 `inquiry.handle`. 스코프 없는 staff 는 보안 감사와 함께 거부된다. 세션 주체와 스코프는 `inquiry.admin.admin_principal` 한 곳(`request.user` → 멤버십의 역할 → 실효 스코프)이 정하고 모든 판단이 그것을 쓴다.

## 보관

`RetentionPolicy("inquiry.keep")`(M13)을 앱 `ready()` 가 등록한다 — 기준 `received_at`, 기본 **1년**(`INQUIRY["RETENTION"]` 으로 바꾼다), 동작 `delete`, 상태와 무관하다. 주기 작업 `kit_jobs` 가 없으면 M13 의 등록 오류.

- 모듈이 아는 딸린 행: 그 문의에 묶인 notify `Message`(접수 알림·답장, `related` 로 찾는다).
- **앱이 더하는 파기 연결**: 문의의 사본·파생물을 다른 표에 두는 앱은 `inquiry.retention.LINKS`(Registry, 앱 적재 때만 등록)에 `문의 → 파기할 행들(DeleteRows·ScrubRows·DeleteFiles)` 함수를 사본을 만드는 변경과 같은 변경에서 더한다. 파기 원장 줄의 `links` 에 연결 종류(모델)별로 남는다. 모듈은 앱의 표를 모른다 — 더하지 않은 사본은 문의가 지워져도 남는다.
- 파기 원장·`PurgeLog`·감사·접속기록에는 개인정보가 없다.

## 앱 이전 길

옛 앱의 평문 문의 표를 한 번 옮기는 길. 입구는 `inquiry.imports.import_record(principal, record)` 한 곳이고, 앱의 일회 명령이 옛 행마다 부른다. 접수·처리와 달리 **이력의 시각·상태를 주어진 대로** 한 번에 쓰므로(전이표를 우회하는 새 행 생성) 스코프와 아래 검사가 그 길을 지킨다.

`ImportedInquiry`(frozen dataclass): `external_ref`·`name`·`body`·`kind`·`received_at` 필수, `email`·`phone`·`contact`(기본 빈 문자열)·`status`(기본 `open`)·`answered_at`·`closed_at`(기본 None). 시각은 시간대가 있는 값이다.

`import_record` 는 `Imported(inquiry, created)` 를 돌려준다.

- **권한**: 스코프 `inquiry.import`(`inquiry.*` 가 포함). 없으면 `NotPermitted`(403)와 보안 감사 — 값 검사보다 먼저다.
- **쓰는 것**: 문의 한 행(이름·이메일·전화·연락처 원문·본문은 봉인, `status`·`received_at`·`answered_at`·`closed_at` 는 주어진 대로, `handled_by` 는 빈 값), 감사 `inquiry.imported`(meta `{"kind"}` — 원문 없음), 접속기록 `import`. 같은 한 트랜잭션이다.
- **쓰지 않는 것**: 사건(`inquiry.received` 등)·접수 알림·답장 메일·IP 한도·`SubmitAttempt`. 옛 문의를 새 접수로 알리지 않는다.
- **멱등**: 같은 테넌트에 같은 `external_ref` 가 이미 있으면 아무것도 쓰지 않고 그 행을 `created=False` 로 돌려준다(건너뜀 — 이미 있는 행의 값은 바뀌지 않는다). 동시에 같은 `external_ref` 를 가져와도 한 행이다(PostgreSQL·MySQL) — 첫 문장이 INSERT 이고 유일 제약이 막는다.
- **전이표**: 새 행 생성은 `INQUIRIES.check_initial(status, 행, imported=True)` 를 거친다 — 선언 `imported={answered, closed}`([core.md 「상태 전이표」](core.md)). 가져온 뒤의 문의는 보통의 전이표를 따른다(`closed` 에서 `answer` 는 `IllegalTransition`, `open` 은 `close` 가능).
- **보관·목록**: 가져온 행은 접수한 행과 같다 — 목록·상세는 마스킹과 `view` 접속기록, 보관은 `received_at` 기준(옛 행은 가져온 직후 파기 대상일 수 있다).

### 가져오기 검사

틀린 칸은 모두 모아 `Rejected(fields={칸: [사유…]})` 한 번 — 그 행만 거부되고 저장·보정은 없다(호출한 쪽이 사유를 모아 다음 행을 계속한다). 감사·접속기록도 남지 않는다.

| 칸 | 사유 | 조건 |
|---|---|---|
| `external_ref` | `required`·`too_long` | 비었음·191자 초과 |
| `kind` | `invalid` | 비었거나 `INQUIRY["KINDS"]` 에 없음 |
| `name`·`email`·`phone`·`contact`·`body` | 접수와 같다(`required`·`too_long`·`invalid`, 셋 다 비면 `email`·`phone` `required`, 원문만 있으면 읽어 채운다) | 이메일 형식·전화 표기·원문·본문 길이 |
| `received_at`·`answered_at`·`closed_at` | `invalid` | 시간대 없는 시각 |
| `received_at` | `future` | 지금보다 5분 넘게 뒤 |
| `answered_at`·`closed_at` | `before_received` | 접수 시각보다 앞 |
| `closed_at` | `before_answered` | 처리 시각보다 앞 |
| `status` | `invalid` | `open`·`answered`·`closed` 밖 |
| `answered_at`·`closed_at` | `not_allowed` | `open` 인데 있음, `answered` 인데 `closed_at` 있음 |
| `answered_at` | `required` | `answered` 인데 없음 |
| `closed_at` | `required` | `closed` 인데 없음(`closed` 의 `answered_at` 은 없어도 된다 — 처리 없이 닫은 문의) |

값 정리는 접수와 같은 공백·소문자·전화 표기·원문 읽기뿐이고, 긴 본문을 자르지 않는다.

### 일회 명령 견본

앱이 `example/` 처럼 일회 명령을 만든다(견본: `booking` 앱의 `import_legacy_inquiries` — 옛 평문 표 `LegacyInquiry` → `import_record`). 순서: ① 가져오는 사람의 `Principal`(스코프 `inquiry.import`)을 멤버십에서 만들고 테넌트 안에서 연다 ② 옛 행을 기본 키 순으로 읽어 `ImportedInquiry` 로 바꾼다(`external_ref` = 옛 기본 키, 처리 시각이 있으면 `answered`, 옛 분류 이름은 `INQUIRY["KINDS"]` 값으로) ③ 행마다 `import_record` — `Rejected` 는 사유를 모아 다음 행으로 ④ `imported=N skipped=M rejected=K` 를 출력하고 거부가 있으면 오류로 끝낸다(다시 돌려도 이미 들어온 행은 건너뛴다). 옛 표는 가져온 뒤 앱이 직접 비운다 — 모듈은 옛 표를 모른다.

## 운영 점검

`manage.py kit_check --deploy`(`core.deploy.findings`·`template_findings`)가 문의함 설정을 본다. 오류가 하나라도 있으면 종료 코드 1.

| 이름 | 갈래 | 조건 |
|---|---|---|
| `inquiry_allow_atomic` | 오류 | `INQUIRY["LIMIT"]["ALLOW_ATOMIC"]` 가 참 — 운영에서는 시험 설정뿐이어야 한다(IP 한도가 바깥 `atomic` 안에서 풀린다) |
| `inquiry_limit` | 오류 | `LIMIT` 의 `WINDOW`·`MAX` 가 1 이상의 정수가 아님(불리언 포함) |
| `inquiry_kinds` | 오류 | `KINDS` 가 비었거나 중복·빈 문자열·문자열 아님 |
| `inquiry_notify` | 오류 | `NOTIFY` 에 `TEMPLATE`·`TO` 중 하나만 있음 |
| `inquiry_template` | 오류 | `REPLY_TEMPLATE`·`NOTIFY["TEMPLATE"]` 가 테넌트의 notify 템플릿에 없음(테넌트마다 한 줄 — DB 를 읽는다) |
| `inquiry_trusted_proxies` | **경고** | `AUDIT["TRUSTED_PROXIES"]` 가 비었음 — 프록시 뒤라면 모든 방문자가 한 IP 로 셈된다(한도가 전체에 걸린다). 프록시 없이 직접 받는 배포는 그대로 둔다 |

봉인 키(`KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY`)는 privacy 의 기존 점검이 본다.

## 앱 어댑터(AI 초안·답장)

모듈은 AI 를 모른다. 견본: 데모 `booking/inquiries.py`.

1. 직원이 사유를 적어 본문을 연다(`reveal`, 접속기록 `reveal`). 키를 잃은 본문(`Unreadable`)은 AI 로 보내지 않고 사람에게 넘긴다.
2. AI 입력은 본문뿐이다(이름·연락처는 열지도 않는다). 승인 제안의 판(`version_of`)은 봉인한 열을 풀어 쓴 값으로 만든다 — 같은 행을 다시 읽어도 같다.
3. 다른 직원이 승인하면(본인 승인 403) 실행 주체 `proposal:<id>` 가 모듈 `reply` 를 부르고, 호출자 키는 승인 id 다 — 같은 승인의 재실행은 새 메일 없이 앞 결과를 돌려준다.
4. `AiRun`·`Proposal` 은 문의의 사본이다. 어댑터는 사본을 만드는 같은 변경에서 `inquiry.retention.LINKS` 에 파기 연결을 등록해야 하고(보관 절), 연결이 지우는 칸은 `AiRun.input_text`·`output`·`error`, `Proposal.payload`·`draft_text`·`reason`·`decision_note` 다.

## 이 판에 없는 것

첨부·스레드·SLA·담당자·다국어는 이 모듈의 범위가 아니다. AI 답변은 모듈에 없고 위 어댑터 견본으로만 있다.
