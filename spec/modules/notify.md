# notify — 알림 발송

설계: [`docs/design.md`](../../docs/design.md) M6. 발송 줄은 코어 Outbox([`core.md`](core.md) 「Outbox·워커」). 이벤트: [`events.md`](../events.md).

Django 앱 `sandcorp_kit.notify`(라벨 `kit_notify`). 코어 Outbox topic `notify.send` 를 등록한다.

## 설정

```python
SANDCORP_KIT = {
    "NOTIFY": {
        # 채널 종류 → 어댑터 클래스 경로(인자 없이 만든다). 생략한 종류는 기본값.
        "CHANNELS": {"email": "sandcorp_kit.notify.channels.SmtpChannel"},
    },
}
```

메일 보낸이는 Django `DEFAULT_FROM_EMAIL`, 메일 서버는 Django 메일 설정(5.2·6.0 `EMAIL_BACKEND`, 6.1 `MAILERS`)을 그대로 쓴다.

## 데이터 모델

### Template (테넌트)

| 필드 | 뜻 |
|---|---|
| `key` | 테넌트 안에서 유일 |
| `channel` | `alimtalk`·`sms`·`lms`·`email` |
| `subject` | 메일 제목(다른 채널은 비움) |
| `body` | 본문. 변수는 `#{이름}`(알림톡 문법) |
| `purpose` | `info`·`ad` |

### Message (테넌트)

| 필드 | 뜻 |
|---|---|
| `recipient` | 전화 또는 메일 |
| `channel`, `template`, `vars` | 템플릿의 채널, 템플릿, 변수(문자열 값) |
| `subject`, `body` | 쌓을 때 그린 결과 |
| `due_at` | 이 시각 전에는 보내지 않는다 |
| `status` | `queued`·`sending`·`accepted`·`delivered`·`failed`·`cancelled`·`unknown` |
| `attempts` | 채널 `send` 를 부른 횟수 |
| `provider_id` | 대행사 접수 id(메일은 `Message-ID`) |
| `idempotency_key` | 테넌트 안에서 유일 |
| `error` | 마지막 오류 |
| `related_type`, `related_id` | 대상 객체(`<앱>.<모델>`, pk) |
| `created_at`, `accepted_at`, `delivered_at` | 접수와 최종 전달을 따로 적는다 |

## 보내기

`notify.send(template_key, to=…, vars=…, due_at=None, related=None, idempotency_key=None) -> Message`

1. 지금 테넌트의 템플릿을 찾는다(없으면 404 `not_found`).
2. 제목·본문을 그린다. 빠진 변수가 있으면 **발송 전** 400 `invalid_args`, `fields = {"vars.<이름>": ["required"]}` — 행을 쓰지 않는다.
3. 멱등 키: 주지 않으면 `<템플릿 키>|<수신자>|<대상 앱.모델>:<pk>`(200자를 넘으면 `sha256:<hex>`). 같은 키의 `Message` 가 있으면 그것을 돌려주고 아무것도 더 쓰지 않는다 — 같은 (템플릿·수신자·대상)은 한 번만.
4. `Message(queued)` 와 Outbox 행(`notify.send`, 키 `message:<id>`, 같은 `due_at`)을 **호출한 쪽 트랜잭션 안에서** 쓴다. 롤백되면 둘 다 없다.

## 발송(Outbox 처리기 `notify.send`)

| 채널 결과 | Message | Outbox 행 | 이벤트 |
|---|---|---|---|
| 접수 | `accepted`, `provider_id`, `accepted_at` | `done` | `notify.message.sent` |
| `TemporaryError` | `queued`, `error` | 재시도(1·5·15·…분), 8번째에 `dead` → `failed` | (dead 때) `notify.message.failed` |
| `PermanentError` | `failed`, `error` | `dead` | `notify.message.failed` |
| (이미 `cancelled`·끝난 메시지) | 그대로 | `done` | — |

- 보낸 뒤 완료 기록 전에 워커가 죽으면, 임대가 끝나 다시 집은 워커가 채널 `lookup(idempotency_key)` 로 먼저 본다: 접수돼 있으면 `accepted`(다시 보내지 않음), 없으면 다시 보낸다. 재조회할 수 없는 채널(`can_lookup=False`)이면 `unknown` — 다시 보내지 않고 사람 확인 대기.

## 채널

`Channel`: `can_lookup`, `send(message) -> SendResult(provider_id, accepted)`, `lookup(idempotency_key) -> SendResult | None`.

| 어댑터 | 내용 |
|---|---|
| `SmtpChannel` | Django 메일로 보낸다. `Message-ID` = `<sha256(멱등 키) 앞 32자@보낸이 도메인>` — 같은 키면 같은 값이라 받는 쪽이 중복을 알아본다. 오류: 연결 끊김·시간 초과·응답 4xx·수신자 전원 4xx → 일시, 응답 5xx·수신자 거절(5xx 포함) → 영구. `can_lookup=False` |
| `FakeChannel` | 시험·데모. 보낸 것을 쌓고 멱등 키로 재조회한다. 정한 오류를 차례로 던지고, n 번째 발송 뒤 프로세스가 죽는 흉내(`crash_after_send`)를 낸다 |

시험은 `use_channels({"email": FakeChannel()})` 로 바꾼다.

## 데모(booking-settlement)

- 수강생 `email`(읽기 스코프 `student.read_contact`).
- 템플릿 `booking.confirmed`(메일) — 학원을 만들 때 `booking.notify.install_templates()`.
- 예약을 `confirmed` 로 바꾸면(`PATCH /api/bookings/<id>`) 같은 트랜잭션에 확정 메일을 쌓는다. 메일 없는 학생은 건너뛴다. 확정이 거부·롤백되면 메일도 없다.
- 시나리오 시험 `example/tests/test_booking_confirm_mail.py`: 요청 프로세스가 커밋 직후 죽어도 다음 워커가 보냄, SMTP 일시 장애 → 1분 뒤 재처리로 1통.
