# notify — 알림 발송

발송 줄은 코어 Outbox([`core.md`](core.md) 「Outbox·워커」). 이벤트: [`events.md`](../events.md).

Django 앱 `sandcorp_kit.notify`(라벨 `kit_notify`). 코어 Outbox topic `notify.send`(발송)·`notify.status`(전달 확인)를 등록한다.

## 설정

```python
SANDCORP_KIT = {
    # 채널 종류 → 어댑터 이름(Slot `notify.channel`, core 「확장」). 생략한 종류는 기본값
    # email→smtp, sms·lms·alimtalk→solapi. 계정을 고르면 {"adapter": "solapi", "account": "<별칭>"}.
    "SLOTS": {"notify.channel": {"email": "smtp"}},
    # 바깥 계정 — 어댑터마다 별칭 → {ID(불변 바깥 계정 id), OPTIONS}. 비밀은 OPTIONS 에.
    "ADAPTERS": {
        "notify.channel": {
            "solapi": {
                "default": {
                    "ID": "<솔라피 계정 id>",
                    "OPTIONS": {
                        "API_KEY": "…", "API_SECRET": "…",
                        "SENDER": "<등록 발신번호>",
                        "PF_ID": "<카카오 채널 id>",  # 알림톡
                    },
                },
            },
        },
    },
    "NOTIFY": {
        "AD_OPT_OUT": "무료수신거부 080…",   # 광고 본문 끝에 붙는 수신거부 안내
        # 전화 채널이 받는 번호 종류(core.phone kind·accept_kind). 채널 값 → "*" → 기본 ["mobile"]
        "ACCEPT_KINDS": {"*": ["mobile"], "alimtalk": ["mobile", "mobile_legacy"]},
    },
}
```

- 시스템 검사 `kit_notify.E001`: 계정마다 — `sms`·`lms` 키가 가리키는 계정의 어댑터가 `SENDER` 를 요구하는데(솔라피) 그 계정 `OPTIONS.SENDER` 가 없다. 메시지에 `<어댑터>/<별칭>`. fake·smtp 만이면 보지 않는다. 기본으로 채운 키는 계정 항목이 있을 때만 본다(문자를 안 쓰는 배포를 막지 않는다).
- 바인딩·계정·「fake 허용」 오류는 core 「확장」의 `kit_core.E151`·`E152`.

메일 보낸이는 Django `DEFAULT_FROM_EMAIL`, 메일 서버는 Django 메일 설정(5.2·6.0 `EMAIL_BACKEND`, 6.1 `MAILERS`)을 그대로 쓴다.

## 데이터 모델

### Template (테넌트)

| 필드 | 뜻 |
|---|---|
| `key` | 테넌트 안에서 유일 |
| `channel` | `alimtalk`·`sms`·`lms`·`email` |
| `subject` | 메일 제목(다른 채널은 비움) |
| `body` | 본문. 변수는 `#{이름}`(알림톡 문법) |
| `purpose` | `info`·`ad`. 알림톡은 `ad` 불가(저장 때 400 `fields={"purpose":["alimtalk_ad"]}`) |
| `kakao_template_code`, `kakao_status` | 알림톡 심사 코드와 상태 `pending`·`approved`·`rejected` |
| `buttons` | 알림톡 버튼(JSON 목록) |
| `fallback_template` | 알림톡이 실패로 끝날 때 보낼 SMS/LMS 문구(변수 같음). 비우면 대체 없음 |

### Message (테넌트)

| 필드 | 뜻 |
|---|---|
| `recipient` | 전화(`sms`·`lms`·`alimtalk` — E.164 canonical) 또는 메일(원문) |
| `channel`, `template`, `vars` | 템플릿의 채널, 템플릿, 변수(문자열 값) |
| `subject`, `body` | 쌓을 때 그린 결과 |
| `due_at` | 이 시각 전에는 보내지 않는다 |
| `status` | `queued`·`sending`·`accepted`·`delivered`·`failed`·`cancelled`·`unknown` |
| `attempts` | 채널 `send` 를 부른 횟수 |
| `provider_id` | 대행사 접수 id(메일은 `Message-ID`) |
| `idempotency_key` | 테넌트 안에서 유일 |
| `default_alias` | 기본 멱등 키의 정규 모양(받는이 canonical). 키를 직접 준 행은 비어 있다. 테넌트 안에서 유일(`kit_notify_message_alias`) |
| `error` | 마지막 오류 |
| `related_type`, `related_id` | 대상 객체(`<앱>.<모델>`, pk) |
| `created_at`, `accepted_at`, `delivered_at` | 접수와 최종 전달을 따로 적는다 |
| `fallback_of` | 대체 SMS/LMS 면 원래 알림톡(유일 — 한 알림톡에 대체는 1통) |

### OptOut (테넌트)

`recipient` — 광고 수신거부 번호·메일. 테넌트 안에서 유일. 한 행이 그 테넌트의 **모든 광고 채널** 거부다.

- 번호는 `core.phone` 의 `canonical` 로 저장한다 — `save` 와 기본 매니저의 쓰기 길 전부(`create`·`get_or_create`·`update_or_create` 의 조회 키까지·`bulk_create`·`bulk_update`·`update`, 곧 `scoped_*` 헬퍼). `recipient` 에 문자열이 아닌 식을 주면 `KitConfigError`. `_base_manager`·raw SQL 은 정규화하지 않는다(이전·옛 모양 시험 전용). 이메일·못 읽는 옛 값은 원문 그대로.
- 쓰기 입구 `notify.opt_out(recipient) -> OptOut`: 번호는 `canonical`(같은 번호의 다른 모양이 이미 있으면 그 행), 이메일(`@`)은 원문. 번호로 못 읽으면 400 `invalid_phone`(행 0). 채널 정책(`ACCEPT_KINDS`)과 무관 — 옛 휴대 번호도 받는다.
- 대조 `opted_out(...)`: 받는이 원문과 그 `canonical` 둘로 찾는다.

### OptOutMerge (테넌트)

`kit_notify.0004_optout_merge` 가 같은 번호의 여러 표기를 한 행으로 합친 기록. `kept_id`·`kept_recipient`(canonical)·`merged_recipient`(지운 행의 원래 표기)·`merged_created_at`·`migration`·`at`. 남는 행은 이미 canonical 인 행(없으면 가장 이른 행)이고 일자는 무리 중 가장 이른 `created_at`. 지운 행마다 한 줄(혼자인 행의 모양 바꾸기는 기록하지 않는다). 이 이전은 되돌리지 않는다(`IrreversibleError`).

### WebhookEndpoint

`id`(ULID, URL 에 들어감), `tenant`, `provider`(`solapi`), `adapter`·`account_id`(그 주소가 받는 바깥 계정), `secret`(서명 비밀, 필드 공개 `secret`, `EncryptedField` 로 봉인해 저장 — extras `privacy` 가 필요하다. 옛 평문 행은 그대로 읽히고 `kit_privacy rotate` 가 봉인한다). `notify.webhooks.register_endpoint(provider, *, adapter=None, account_id=None)` 로 지금 테넌트에 만든다 — 계정을 주지 않으면 지금 바인딩에서 그 어댑터의 계정, 없으면 그 어댑터 설정 계정이 하나일 때만(아니면 400 `invalid_binding`). 고른 계정의 `TENANTS` 밖 테넌트도 400 `invalid_binding`(보안 기록 `core.slot.denied`, `entrance=webhook`).

`Message` 의 `adapter`·`account_id` 는 첫 발송이 `sending` 저장과 같은 저장으로 고정한다(core 「테넌트 바인딩」 계정 고정). 유일 `(tenant, adapter, account_id, provider_id)`(`provider_id`·`account_id` 가 빈 행 제외).

## 보내기

`notify.send(template_key, to=…, vars=…, due_at=None, related=None, idempotency_key=None, consent=False) -> Message`

1. 지금 테넌트의 템플릿을 찾는다(없으면 404 `not_found`). 알림톡은 `kakao_status=approved` 여야 한다(아니면 400 `fields={"template":["not_approved"]}`).
2. 전화 채널이면 받는이를 `core.phone` 으로 읽는다. 못 읽거나 채널 `ACCEPT_KINDS` 밖이면 **행을 쓰기 전** 400 `invalid_phone`(`reason`, `not_mobile` 이면 `kind`). 받는이는 canonical 로 저장하고, 대행사에는 `national()`(`010…`)로 보낸다. 메일은 그대로.
2. 제목·본문을 그린다. 빠진 변수가 있으면 **발송 전** 400 `invalid_args`, `fields = {"vars.<이름>": ["required"]}` — 행을 쓰지 않는다. 광고는 아래 「광고」를 먼저 검사한다. 템플릿 채널이 `sms`·`lms` 면 그린 본문 길이로 둘 중 하나를 고른다(「길이」).
3. 멱등 키: 주지 않으면 `<템플릿 키>|<수신자 canonical>|<대상 앱.모델>:<pk>`(200자를 넘으면 `sha256:<hex>`). 같은 키의 `Message` 가 있으면 그것을 돌려주고 아무것도 더 쓰지 않는다 — 같은 (템플릿·수신자·대상)은 한 번만. 찾을 때 `default_alias` 도 본다: 같은 번호를 다른 모양(`010-…`·`+82…`·숫자만)으로 다시 불러도, 이전 전 원문 키로 쓴 행도 그 행이다.

`queue_message(message, due_at)` 도 같은 읽기·정책 검사를 한다.

이전 `0003_message_default_alias`: 기본 키 모양의 옛 행에 별칭을 채운다(같은 별칭이 겹치면 먼저 만든 행만, 나머지는 비우고 경고). 아직 보내지 않은 전화 행(`queued`·`sending`·`accepted`·`unknown`)의 받는이는 canonical 로 바꾸고, 못 읽는 행은 그대로 둔다 — 발송 때 `failed`·`error=invalid_phone`, 대체 발송 없음.
4. `Message(queued)` 와 Outbox 행(`notify.send`, 키 `message:<id>`, 같은 `due_at`)을 **호출한 쪽 트랜잭션 안에서** 쓴다. 롤백되면 둘 다 없다.

### 길이

SMS·LMS 길이는 EUC-KR 바이트로 센다(한글 2, ASCII 1). 90바이트 이하 SMS, 넘으면 LMS(2,000바이트까지, 넘으면 400 `message_too_long`, `extra.bytes`). EUC-KR 로 쓸 수 없는 글자(이모지, 완성형 밖 한글 등)는 400 `unencodable_char`, `extra.position`(0부터)·`extra.char`. 벡터 `vectors/notify/sms-length.json`.

### 광고(`purpose=ad`)

| 검사 | 거부 |
|---|---|
| `consent=True` 를 주지 않음 | 400 `fields={"consent":["required"]}` |
| 보낼 시각(`due_at` 또는 지금)이 서울 21:00–08:00 | 400 `fields={"due_at":["ad_night"]}` |
| 수신자가 `OptOut` 에 있음 | 400 `fields={"to":["opted_out"]}` |

통과하면 본문이 `(광고)<본문>\n<AD_OPT_OUT>` 이 된다. 수신거부 목록은 광고에만 적용한다(정보성은 보낸다). 알림톡 실패 뒤 대체 발송(`fall_back`)도 같은 수신 거부 검사를 거친다(광고면 대체하지 않는다).

### 예약 취소·변경

`notify.cancel(message)`, `notify.reschedule(message, due_at)` — 메시지가 `queued` 이고 Outbox 행이 아직 `pending`(워커가 집기 전)일 때만. 아니면 409 `message_not_queued`. 행을 잠그고 바꾸므로 워커와 겹치지 않는다. 취소하면 Message `cancelled`, 행 `done`.

## 발송(Outbox 처리기 `notify.send`)

첫 발송은 `sending` 과 같은 저장으로 계정을 고정하고(`channel.pin`), 재시도·`notify.status`·웹훅 재조회는 고정한 계정으로(`resolve_recorded`) — 바인딩이 그 사이에 바뀌어도 옛 계정이다. 고정한 계정 `ID` 가 설정에 없으면 다른 계정으로 대신하지 않고 `unknown` + 운영 로그(`kit_check` 도 실패). 상태 조회에서 고정 없는 옛 행은 지금 바인딩으로 고정한 뒤 조회한다(고정이 안 되면 `unknown`).

| 채널 결과 | Message | Outbox 행 | 이벤트 |
|---|---|---|---|
| 접수 | `accepted`, `provider_id`, `accepted_at` | `done` | `notify.message.sent` |
| `Transient` | `queued`, `error` | 재시도(1·5·15·…분), 8번째에 `dead` → `failed` | (dead 때) `notify.message.failed` |
| `Rejected` | `failed`, `error` | `dead` | `notify.message.failed` |
| `NotFound`·`Conflict`·`NotPermitted` | `failed`(`failed()` 콜백) | `dead` | `notify.message.failed` |
| `NeedsHuman`(응답 없이 끊김) | `unknown` — 대체 발송 없음 | `unknown` | — |
| 설정 오류(`KitConfigError`·`ImproperlyConfigured`) | `failed` — 대체 발송 없음 | `dead` | `notify.message.failed` |
| (이미 `cancelled`·끝난 메시지) | 그대로 | `done` | — |

- 보낸 뒤 완료 기록 전에 워커가 죽으면, 임대가 끝나 다시 집은 워커가 채널 `lookup(idempotency_key)` 로 먼저 본다: 접수돼 있으면 `accepted`(다시 보내지 않음), 없으면 다시 보낸다. 재조회할 수 없는 채널(능력 `lookup` 없음)이면 `unknown` — 다시 보내지 않고 사람 확인 대기.

## 전달 확인(Outbox 처리기 `notify.status`)

접수(`accepted`)만으로는 수신자 단말에 닿았는지 모른다. 채널이 `tracks_delivery` 면 접수 때 확인 행을 쌓는다 — 접수 시각에서 **10·30·120·360·1440분**에 채널 `status(provider_id)` 를 부른다. jobs 없이 Outbox 만으로 돈다.

| 결과 | Message | 다음 |
|---|---|---|
| `delivered` | `delivered`, `delivered_at` | `notify.message.delivered` |
| `failed` | `failed` | `notify.message.failed`, 알림톡이면 대체 발송 |
| `pending` | 그대로 | 다음 단계 행. 1440분째에도 `pending` 이면 `unknown` + 운영 로그(`sandcorp_kit.ops` ERROR) |

이미 `accepted` 가 아닌 메시지는 건드리지 않는다(웹훅이 먼저 끝냈을 때).

### 대체 발송

알림톡이 `failed` 로 끝나고 템플릿에 `fallback_template` 이 있으면, 키트가 그 문구로 SMS/LMS 를 **한 번** 쌓는다(멱등 키 `fallback:<원래 id>`, `fallback_of` 유일). 대행사 자체 대체(`disableSms`)는 끈다 — 두 번 가지 않게. 대체 채널의 `ACCEPT_KINDS` 로 다시 검사해 밖이면 쌓지 않고 운영 경고(「정책 거부」)를 남긴다.

## 결과 웹훅

`POST /kit/notify/webhooks/solapi/<endpoint id>/` (데모 URL. `notify.webhooks.webhook_urls()` 를 붙인다)

1. 엔드포인트가 없으면 404.
2. 헤더 `X-Solapi-Signature: t=<유닉스 초>,v1=<hex>` 를 검사한다. `v1 = HMAC-SHA256(key = hex(SHA1(secret)), msg = "<t>.<원본 본문 바이트>")`. 서명이 없거나 옛 방식(`X-Solapi-Secret`)뿐이면 `signature_missing`, `|지금 − t| > 300초` 면 `signature_expired`, 다르면 `signature_invalid` — 모두 401 `invalid_signature` 와 보안 기록(`notify.webhook`, `meta.reason`). `t` 가 ASCII 숫자가 아니거나 `v1` 에 비 ASCII 글자가 있으면 400 `invalid_args`(보안 기록 `signature_malformed`).
3. 본문(배열)의 `messageId` 마다, 엔드포인트의 (테넌트, 어댑터, 계정 `ID`) 안에서 `provider_id` 가 같은 메시지를 찾는다. 없으면(다른 테넌트·다른 계정 것 포함, 계정 없는 엔드포인트) 보안 기록 `unknown_message`, 바꾸지 않는다. 계정을 옮긴 뒤 옛 엔드포인트로 온 웹훅은 옛 계정 기록에만 붙고, 재조회는 그 기록의 계정으로 한다.
4. 찾은 메시지는 **본문의 상태를 믿지 않고** `notify.status` 행을 바로 쌓는다(멱등 키 `webhook:<endpoint>:<messageId>:<서명된 본문 항목의 sha256 앞 32자>` — 같은 웹훅이 다시 와도 행 하나. 서명 밖 머리 `X-Solapi-Event-Name` 은 키에 넣지 않는다). 처리는 위 「전달 확인」과 같고 다음 단계를 잇지 않는다.
5. 200.

벡터 `vectors/notify/solapi-webhook.json`.

## 채널

`Channel`(Slot `notify.channel` 의 인터페이스, keyed: `email`·`sms`·`lms`·`alimtalk`, 테넌트마다): 능력 `lookup`·`tracks_delivery`(어댑터 `capabilities`, `channel.supports(능력, 키)`), `send(message) -> SendResult(provider_id, accepted)`, `lookup(idempotency_key) -> SendResult | None`, `status(provider_id) -> delivered|pending|failed`.

오류는 코어 갈래로 올린다: `Transient`(재시도), `Rejected`(실패), `NeedsHuman`(보냈는지 모름 → `unknown`). 위 「발송」 표, 보존 계약 벡터 `core/compat/notify-message/`.

| 어댑터 이름 | 클래스 | 내용 |
|---|---|---|
| `smtp` | `SmtpChannel` | Django 메일로 보낸다. `Message-ID` = `<sha256(멱등 키) 앞 32자@보낸이 도메인>` — 같은 키면 같은 값이라 받는 쪽이 중복을 알아본다. 오류: DATA 앞 연결 끊김·시간 초과·응답 4xx·수신자 전원 4xx → 일시, 응답 5xx·수신자 거절(5xx 포함) → 영구, DATA 를 보낸 뒤 끊김·시간 초과 → 모름(`unknown`, 다시 보내지 않음). 메일 백엔드에 시간 한도가 없으면 점검 경고 `kit_notify.W001`, TLS 가 꺼져 있으면 `kit_notify.W002`(TLS 를 켜면 인증서·이름 검증). 능력 없음(`lookup` 없음) |
| `solapi` | `SolapiChannel` | SMS·LMS·알림톡(「솔라피」). 생성자 `(options, *, account, transport=None)` — 계정 `OPTIONS` 의 `API_KEY`·`API_SECRET`·`SENDER`(필수 `required_options`)·`PF_ID`. 계정 `SENDER` 가 보내는 본문의 `from` 이 된다. `tracks_delivery` |
| `fake` | `FakeChannel` | 시험·데모(`fake=True`, 「fake 허용」일 때만 — core 「확장」). 보낸 것을 쌓고 멱등 키로 재조회한다. 정한 오류를 차례로 던지고, n 번째 발송 뒤 프로세스가 죽는 흉내(`crash_after_send`)를 낸다. `lookup`. 해석할 때마다 새 인스턴스 |

대체 사슬 `alimtalk` → `sms`(`channel.chain(키)`, 90바이트 넘으면 `lms` — 아래 「대체 발송」). 시험은 `slots.channel.override({"email": FakeChannel()})`(`from sandcorp_kit.notify import slots`, `TESTING` 일 때만)로 바꾼다. `FakeChannel.results[provider_id]` 로 `status` 결과를 정한다(기본 `pending`).

### 솔라피

- 보내기 `POST /messages/v4/send-many/detail`, 본문 `{"messages":[…]}` 하나. 인증 `Authorization: HMAC-SHA256 apiKey=…, date=<ISO 8601 UTC>, salt=<무작위>, signature=hex(HMAC-SHA256(API_SECRET, date+salt))`.
- 메시지: SMS `type=SMS`, LMS `type=LMS`(+`subject`), 알림톡 `type=ATA` + `kakaoOptions={pfId, templateId, variables{"#{이름}":값}, disableSms:true}`. 예약 발송은 대행사에 맡기지 않는다(Outbox `due_at`).
- 바깥 호출은 관문 `configured("notify.solapi", limits=Limits.API)` — 서명은 `Signer` 로 보내기·상태 끝점에만, 요청마다 새로. 관문 거부(사설 주소 등) → 설정 잘못(`KitConfigError`, 영구·대체 없음).
- 결과: 연결 실패·5xx·429 → 일시, 4xx·`failedMessageList` 가 비지 않음 → 영구, 요청을 보낸 뒤 응답을 못 읽음(끊김·시간 초과·압축 응답) → 모름(다시 묻지 않음). 접수 id = `messageList[0].messageId`.
- 상태 `GET /messages/v4/list?messageId=…` — `messageList` 는 messageId 를 키로 하는 객체. `statusCode` 4000 → delivered, 2000·3000 → pending, 그 밖 → failed. 조회가 실패하면 일시 — 메시지 상태는 그대로 두고 다음 조회에서 다시 본다.
- 사용자 정의 값으로 목록을 거를 수 없어 멱등 키 재조회가 안 된다(능력 `lookup` 없음).
- 시험은 `SolapiChannel(options, transport=SolapiChannel.transmitter(options, network=…))` 에 가짜 네트워크(`core.outbound.testing.FakeNetwork`)를 넣고 `vectors/notify/recorded/solapi/` 고정본(문서 예시)을 돌려준다. 실계정 녹화는 L02.

## 데모(booking-settlement)

- 수강생 `email`(읽기 스코프 `student.read_contact`).
- 템플릿 `booking.confirmed`(메일) — 학원을 만들 때 `booking.notify.install_templates()`.
- 예약을 `confirmed` 로 바꾸면(`PATCH /api/bookings/<id>`) 같은 트랜잭션에 확정 메일을 쌓는다. 메일 없는 학생은 건너뛴다. 확정이 거부·롤백되면 메일도 없다.
- 시나리오 시험 `example/tests/test_booking_confirm_mail.py`: 요청 프로세스가 커밋 직후 죽어도 다음 워커가 보냄, SMTP 일시 장애 → 1분 뒤 재처리로 1통.
- 템플릿 `booking.reminder`(알림톡, 대체 SMS 문구 있음). 확정된 예약에 시작 시각이 있으면 **시작 24시간 전**으로 1통 예약(`booking.services.sync_reminder`, 같은 트랜잭션). 시작 시각을 옮기면 예약도 옮기고, 예약 취소·시간 지우기면 알림 취소. 이미 나간 뒤 시간을 바꾸면 새 시각으로 1통 더.
- 시나리오 시험 `example/tests/test_booking_class_reminder.py`: 전날 발송, 시간 변경, 취소, 알림톡 실패 → SMS 1통.

## Spring 판

규약은 같다(같은 벡터). 모듈 `kit-notify`(패키지 `kr.co.sandcorp.kit.notify`), 표 `kit_notify_*` 는 Flyway `V7`(Django 표와 같은 열·제약, `SchemaContractTest`). 스타터 속성 `sandcorp.kit.notify.enabled=true`(켜는 스위치)·`ad-opt-out`·`accept-kinds`, 워커는 `sandcorp.kit.worker.enabled=true`(같은 프로세스 반복, 기본 끔 — 운영은 별도 프로세스).

| 규약 | Spring |
|---|---|
| `notify.send` | `NotifyService.send(templateKey, to, vars, dueAt, related, idempotencyKey, consent)` — 호출한 쪽 트랜잭션 안. 대상 객체는 `Related("<앱>.<모델>", pk)` |
| Slot `notify.channel` | `NotifySlots.CHANNEL`(keyed, 대체 사슬 `alimtalk → sms`). 어댑터 `SmtpChannel`·`SolapiChannel`·`FakeChannel` 은 `(options, account)` 생성자 고정이라 바깥 자원(허용 출처·네트워크·메일 전송기)은 `NotifyRuntime` 에서 얻는다 |
| 메일 보내기 | `MailTransport`(`Mail` 한 통을 `deliver`, 실패는 `MailFailure`). 실제 SMTP 세션은 앱이 꽂는다 — 키트에는 JavaMail 의존이 없다. 분류는 규약 그대로(DATA 앞 끊김·4xx 일시, 5xx 영구, DATA 뒤 끊김 모름) |
| Outbox 처리기 | `NotifyDelivery.sendHandler`(topic `notify.send`)·`statusHandler`(`notify.status`) |
| 결과 웹훅 | `SolapiWebhook.handle(endpointId, headers, body)`(서블릿을 모른다) + 스타터의 `KitNotifyController` `POST /kit/notify/webhooks/solapi/{endpoint}/`. 엔드포인트는 `WebhookEndpoints.register()` |
| 사건 | `NotifyEvents`(스타터는 `NotifyMessageEvent(name, messageId)` 를 Spring 이벤트로 낸다 — 상태를 쓴 트랜잭션 안) |

차이(이 언어에서 뜻이 없거나 이번에 안 한 것):

- 웹훅 엔드포인트의 `secret` 은 평문 저장이다(필드 봉인은 privacy 모듈의 몫 — Spring 판에 없다).
- `OptOutMerge` 표는 만들되(표 계약) 쓰는 코드는 없다 — Django 이전 `0004` 의 흔적이고 새 DB 에는 합칠 옛 행이 없다.
- 보안 기록 `notify.webhook` 의 `request_id` 는 요청 문맥이 있을 때만 붙는다.
- 사건은 Outbox `core.event` 로 발행하지 않고 Spring 이벤트로만 낸다(`core.events` 발행 입구는 이 판에 아직 없다).

