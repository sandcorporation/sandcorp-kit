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

`submit(submission, *, ip, principal=None)` 한 곳이 모든 접수의 입구다. 검증 → 봉인 저장 → 감사 `inquiry.submitted` 를 한 트랜잭션으로 한다. 감사에는 id·`kind` 만 싣고 값 diff 는 남기지 않는다. `ip` 는 받기만 한다(한도는 뒤 티켓).

| 입력 | 규칙 | 틀리면 `Rejected.fields` |
|---|---|---|
| `name` | 앞뒤 공백 제거, 1–100자 | `required` · `too_long` |
| `email` | 소문자·공백 제거, `a@b.c` 꼴, 254자 이하 | `invalid` |
| `phone` | `core.phone.parse(...).canonical` 로 저장 | `invalid` |
| `email`·`phone` | 둘 중 하나는 있어야 한다 | 둘 다 `required` |
| `body` | 앞뒤 공백 제거, 1–`BODY_MAX`자(기본 4000), **봉인 전 평문 길이** | `required` · `too_long` |
| `kind` | 비면 선언한 첫째(선언이 없으면 `general`), 선언한 값만 | `invalid` |

틀린 칸은 모두 모아 한 번에 돌려준다.

설정(`SANDCORP_KIT["INQUIRY"]`): `KINDS`(기본 `["general"]`), `BODY_MAX`(기본 4000).

## HTTP

| 길 | 뜻 |
|---|---|
| `POST /kit/inquiry/submit/` | 접수. 익명 허용. 본문 JSON `{name, email?, phone?, body, kind?}`(모르는 키 `not_allowed`, 문자열 아닌 값 `invalid` — 400). 201 `{"status": "received"}` — 접수 번호를 주지 않는다 |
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

입력 `Rejected` / 스코프 없음·세션 CSRF 실패 `NotPermitted` / 틀린 질의 `InvalidFilter`(400) / 틀린 본문 `InvalidArgs`.

## 이 판에 없는 것

IP 한도·honeypot(`SubmitAttempt`), 접수 사건, `answer`·`close`·답장의 서비스·HTTP, 알림, 보관, admin, 앱 이전은 뒤 티켓이다.
