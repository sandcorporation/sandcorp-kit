# payments — 결제 공통·토스 (M9, `kit_payments`)

결제 대행사(PG)로 승인·취소·환불을 하고 PG 를 **정본**으로 상태를 맞춘다. 첫 판의 어댑터는 `toss`(토스페이먼츠)와 시험·데모용 `fake` 이다. 포트원·일할 계산·정산은 이 판의 범위 밖이다(설계 §M9, 티켓 K27 이후). HTTP 규약: [`openapi/payments.yaml`](../openapi/payments.yaml). 이벤트: `payments.payment.paid`·`payments.payment.cancelled`·`payments.refund.completed`([`events.md`](../events.md)). 벡터: `spec/vectors/payments/`.

## 어댑터 — Slot `payments.gateway`

키 있는 자리(`keyed`, 키 = PG 이름 `toss`), 테넌트마다 상점(`per_tenant` — 계정 옵션이 상점). 바인딩이 없으면 암묵 `fake` — `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 해석이 거부된다(E152). 능력(닫힌 집합): `manual_confirm`(승인을 키트가 따로 호출), `partial_cancel`, `virtual_account`.

| 어댑터 | 옵션(계정) | 뜻 |
|---|---|---|
| `toss` | `SECRET_KEY`(비밀)·`CLIENT_KEY`·`MERCHANT_ID`·`BASE_URL`, 선택 `WEBHOOK_SECRET`(비밀) | 토스페이먼츠 결제 API(v1). 능력: `manual_confirm`·`partial_cancel`·`virtual_account` |
| `fake` | 선택 `WEBHOOK_SECRET` | 프로세스 메모리 PG. 시험 고리(`PG.pay`·`set_status`·`fail(op, mode)`·`before_fetch`·`calls`·`cancel_effects`)를 가진다 |

`Gateway`: `prepare(payment) → CheckoutParams`, `confirm(payment, client_result) → PgSnapshot`, `fetch(payment) → PgSnapshot`(`NOT_FOUND_PAYMENT` 면 없음), `cancel(payment, refund) → PgCancel`, `verify_webhook(request) → WebhookEvent`. 어댑터는 PG 응답을 `PgSnapshot`(정규화된 상태·금액·통화·주문 id·PG 거래 id·상점·취소 합계)으로 돌려줄 뿐 `Payment` 를 고치지 않는다 — 저장·결속 검사는 `service` 한 곳이다.

외부 호출은 모두 `core.outbound` 관문의 `configured` 전송기로만 한다. 토스의 Basic 인증 머리는 **정확한 경로**에만 실리고(`Target` 은 접두어가 아니다) 경로가 결제마다 달라 호출마다 그 경로로 전송기를 만든다. 효과 갈래: 요청이 나가기 전 실패(`effect=none`)는 `Transient`, 쓰기 요청 뒤 응답을 잃으면(5xx·시간 초과) `Uncertain`(재조회로 확정), 4xx 는 `GatewayRejected(pg_code)`, 401·403 과 관문 거부는 설정 오류(`KitConfigError`)이다.

### 기록 고정(recorded resolution)

결제는 첫 PG 호출 **전에** 어댑터·계정(`adapter`, `account_id`)을 `Payment` 에 못박는다. 이후 같은 결제의 승인·재조회·취소·웹훅은 설정이 바뀌어도 그 계정으로만 간다(`resolve_recorded`, `pin`). 계정이 사라졌으면 구성 오류로 멈춘다 — 다른 상점으로 흘러가지 않는다.

## 모델

| 모델 | 칸 |
|---|---|
| `Payment` | `id`(ULID = PG 에 넘기는 `orderId`), `tenant`, `order_ref`, `attempt`, `name`, `amount`, `currency`(KRW), `status`, `gateway`, `adapter`, `account_id`, `store_id`, `pg_tid`(**비밀**), `method`, `paid_at`, `receipt_url`, `raw`(**비밀** — 허용 칸만, `mask.py`), `cancelled_amount`, `last_event_at`, `mismatch`, `version`, `created_at` |
| `Refund` | `id`, `payment`, `amount`, `reason`, `status`, `requested_by_user`, `idempotency_key`(테넌트 안 유일), `pg_cancel_id`, `version`, `created_at`, `completed_at` |
| `PaymentEvent` | `(tenant, adapter, account_id, event_id)` 유일 — 웹훅 `eventId` 중복 제거 |
| `WebhookEndpoint` | 테넌트·PG·계정에 묶인 웹훅 주소. 주소 토큰은 `<엔드포인트 id>.<비밀>` 이고 DB 에는 `secret_hash` 만 둔다 |

결제 하나에 시도(`attempt`)가 여럿일 수 있다 — 주문(`order_ref`)에 열린 결제(`ready`·`pending`·`waiting_deposit`·`paid`·`partial_cancelled`·`unknown`)가 있으면 새로 시작할 수 없다(`order_not_payable`). `failed`·`expired`·`cancelled` 뒤에는 새 시도가 `attempt + 1` 로 생긴다.

모든 쓰기는 **판 조건부**(`UPDATE … WHERE version = <읽은 판>`)다. 영향 행이 0 이면 다시 조회해 한 번 더(최대 3번) 시도한다 — 늦게 도착한 낡은 조회가 이미 저장된 더 새 상태를 되돌리지 못한다.

### 전이표

`payments.service.PAYMENTS`(`kit_payments.Payment.status`), `REFUNDS`(`kit_payments.Refund.status`). 표 모양은 `vectors/payments/transitions-payment.json`·`transitions-refund.json`.

| Payment 상태 | 종류 | 들어오는 간선(원천 → 이 상태) |
|---|---|---|
| `ready` | open(처음) | `to_ready`: unknown |
| `pending` | open | `to_pending`: ready·unknown·pending |
| `waiting_deposit` | open | `to_waiting_deposit`: ready·pending·unknown·waiting_deposit |
| `paid` | open | `to_paid`: ready·pending·waiting_deposit·unknown |
| `partial_cancelled` | open | `to_partial_cancelled`: paid·partial_cancelled·unknown |
| `unknown` | open(재조회가 푼다) | `to_unknown`: ready·pending·waiting_deposit |
| `cancelled` | done | `to_cancelled`: ready·pending·waiting_deposit·paid·partial_cancelled·unknown |
| `failed` | failed | `to_failed`: ready·pending·waiting_deposit·unknown |
| `expired` | failed | `to_expired`: ready·pending·waiting_deposit·unknown |

| Refund 상태 | 종류 | 간선 |
|---|---|---|
| `reserved` | open(처음) | `unsent`: requested → reserved(요청이 PG 에 닿지 않음) |
| `requested` | open | `request`: reserved |
| `unknown` | open | `to_unknown`: requested(응답을 잃음) |
| `completed` | done | `complete`: reserved·requested·unknown |
| `failed` | failed | `fail`: requested·unknown |

## 시작 → 승인

1. `prepare(principal, order_ref, gateway=)` — 스코프 `payments.pay`. 고객 앱의 **주문 해석기**(`@order_resolver("<종류>")`, `order_ref = <종류>:<id>`)가 금액·이름을 돌려준다. 해석기는 주체가 그 주문을 결제할 수 있는지(소유·상태)를 스스로 판단해 `NotFound`·`NotPermitted`·`Conflict` 로 거절한다. 0 이하 금액은 설정 오류. **클라이언트가 보낸 금액은 받지 않는다.** 결제 행(`ready`)을 만들고 결제창 값(`payment_id`·금액·상점·클라이언트 키)을 돌려준다.
2. 고객이 결제창에서 결제한다.
3. `complete(principal, payment_id, client_result)` — 결과의 `orderId`·금액이 서버 값과 다르면 PG 호출 없이 거절한다(`payment_mismatch`). 아니면 PG 승인 API(토스: `paymentKey` 로 `confirm`)를 부르고, 응답을 **그대로 믿지 않고** PG 재조회(`fetch`)로 확정한 뒤 저장한다. 응답을 잃었으면(`Uncertain`) 재조회로 정한다 — PG 에 기록이 없으면 `ready` 로 돌린다.
4. 가상계좌는 `waiting_deposit` 으로 받는다(첫 판 데모 범위 밖).

저장 전 **결속 비교**: (상점·`payment_id`·주문 id·금액·통화·PG 거래 id)가 `Payment` 와 모두 맞아야 반영한다. 하나라도 다르면 상태를 바꾸지 않고 `mismatch`(사유 목록)만 표시하고 운영 알림을 낸다. `pg_tid` 는 처음 한 번 정해지면 바뀌지 않는다.

`confirm_manual(principal, payment_id, payment_token)` 은 `manual_confirm` 능력 어댑터에서 승인을 키트가 따로 호출하는 입구다(같은 규칙을 지난다).

## 웹훅 `POST /kit/payments/webhooks/<gateway>/<token>/`

- 인증은 ① 주소 토큰(해시 비교 — 틀리면 404) ② 어댑터 서명 확인(`verify_webhook`, 틀리면 401 과 보안 기록 `payments.webhook`·`invalid_signature`). 토스 상태 웹훅에는 서명 머리가 없다 — 주소의 비밀이 인증이고, 계정에 `WEBHOOK_SECRET` 이 있으면 `tosspayments-webhook-signature` 도 본다. fake 는 `X-Fake-Signature`(HMAC-SHA256 본문).
- 본문은 **다시 조회하라는 신호**일 뿐이다 — 상태·금액은 PG 재조회 결과로만 정한다. 본문 최대 64 KiB.
- 결속은 주소가 정한 (테넌트, 어댑터, 계정 ID) 안의 결제 id 만. 다른 계정의 결제 id 는 `unknown_payment` 로 무시한다(200).
- 안정된 `eventId` 가 있으면 `PaymentEvent` 로 같은 id 를 재조회 없이 버린다. 없으면 매번 재조회하되 저장은 멱등이다.
- 재조회가 실패(`Transient`·`Uncertain`)하면 503 — PG 가 다시 보낸다. 결속 불일치는 200(재전송으로 풀리지 않는다)과 `mismatch` 표시.

## 환불

`request_refund(principal, payment_id, amount=, reason=, idempotency_key=)` — 스코프 `payments.refund`.

1. 결제 행을 `SELECT … FOR UPDATE` 로 잠그고 **환불 가능액 = 결제 금액 − (reserved·requested·unknown·completed 환불 합)** 을 계산한다. 요청액이 더 크면 `refund_not_allowed`(`reason=exceeds`). 결제 상태가 `paid`·`partial_cancelled` 가 아니면 `reason=state`. 전액이 아닌데 어댑터에 `partial_cancel` 능력이 없으면 `reason=partial`.
2. `Refund(reserved)` 를 만들고 커밋한다 — 예약이 가능액을 줄인다.
3. 커밋 뒤 PG 취소를 부른다(멱등 키 = 환불 id). 결과: 완료 → `completed`(결제는 `partial_cancelled`/`cancelled`, 사건 `payments.refund.completed`), 거절 → `failed`(예약 해제), 요청이 안 나감 → `reserved` 로 되돌림, 응답을 잃음 → `unknown` 으로 **예약을 쥔 채** 남는다.
4. `unknown` 환불은 PG 취소 목록 합계로 대조해 확정한다(`reconcile_refunds`) — 주기 재조회가 맡는다.

같은 `idempotency_key` 는 먼저 만든 환불을 그대로 돌려준다(PG 취소 1번, 동시 요청도). 같은 키로 결제·금액이 다르면 `refund_not_allowed`(`reason=idempotency`). 동시에 서로 다른 키로 전액 환불을 요청하면 결제 행 잠금이 가능액 계산을 직렬화해 한 쪽만 예약된다.

사람 승인이 필요한 환불은 앱이 `approval="human"` 동작으로 감싼다 — 데모 `payments.refund` 동작과 MCP 도구 `refund_payment`(아래 「데모」).

## 재조회

주기 작업 `payments.refetch`(`*/10 * * * *`, `scope=tenant`, `kit_jobs` 가 깔려 있을 때 자동 등록)와 관리 명령 `manage.py kit_payments refetch [--tenant <slug>]`. 미확정 결제(`pending`·`waiting_deposit`·`unknown`)와 확정 못 한 환불을 PG 에서 다시 조회한다. 24시간(`STUCK_AFTER`) 넘게 풀리지 않으면 `stuck` 으로 세고 운영 알림을 낸다. `manage.py kit_payments webhook <gateway> --tenant <slug>` 는 웹훅 주소를 만든다(비밀은 한 번만 보인다).

## 이벤트

`declare_event` 선언(`core.events.emit`, 구독자는 커밋 뒤 배달). 본문(`payload`)은 id·금액만 — PG 거래 id·영수증 주소·카드 정보는 넣지 않는다. 자세한 칸은 [`events.md`](../events.md).

- `payments.payment.paid` / `payments.payment.cancelled` — 상태 사건은 (결제, 새 상태, 새 판)마다 하나이고 `event_id = <결제>:<상태>:<판>` 이라 같은 사건은 한 번만 배달된다.
- `payments.refund.completed` — 환불이 `completed` 로 쓰인 트랜잭션 안.

## 스코프·권한

| 스코프 | 입구 |
|---|---|
| `payments.pay` | `prepare`·`complete`·`confirm` |
| `payments.read` | 결제 조회 |
| `payments.refund` | `request_refund` |

모든 입구가 같은 서비스 함수를 지난다 — HTTP·웹훅·관리 명령·주기 작업. 결제·환불·웹훅 주소는 테넌트 격리 모델이고 다른 테넌트의 결제는 404 다. 웹훅 주소 토큰은 한 테넌트·한 계정에만 묶인다.

## 오류

[`openapi/core.yaml`](../openapi/core.yaml) 오류 형식을 따른다.

| 코드 | 상태 | 뜻 |
|---|---|---|
| `payment_mismatch` | 409 | 클라이언트 결과·PG 응답이 서버 값과 다르다 |
| `refund_not_allowed` | 409 | `extra.reason`: `exceeds`·`state`·`partial`·`idempotency` |
| `order_not_payable` | 409 | 이미 진행 중이거나 결제된 주문 |
| `payment_rejected` | 400 | PG 가 거절(`extra.pg_code`) |
| `payment_uncertain` | 500 | 응답을 잃었고 재조회로도 못 정했다 — 사람이 본다 |
| `invalid_signature` | 401 | 웹훅 서명 불일치 |

## 비밀·개인정보

`pg_tid`·`raw`·웹훅 비밀·`SECRET_KEY` 는 응답·로그·`repr`·오류 메시지·감사 기록에 나오지 않는다(`FieldRule(secret=True)`, `payment_json` 은 공개 모양만 — `pg_tid`·`raw`·`mismatch` 원문 없음, `needs_review` 불리언만). `Payment.raw` 는 허용 목록으로만 채운다(카드 번호·`secret`·결제 키·구매자 정보는 버린다).

## 시험·벡터

- `vectors/payments/recorded/toss/*.json` — 토스 문서 예시를 옮긴 응답 고정본(실계정 녹화는 L01). 어댑터는 `FakeNetwork` 로 이것을 재생한다.
- `vectors/payments/transitions-payment.json`·`transitions-refund.json` — 전이표 `as_table()`.
- 갱신 순서 시험: A 가 `paid` 를 조회한 뒤 멈추고 B(취소 웹훅)가 `cancelled` 를 저장하면 A 의 저장은 영향 행 0 → 재조회 → 최종 `cancelled`(되돌림 0). 환불 응답과 주기 재조회가 겹쳐도 쓰기는 한 번.

## 데모(booking-settlement)

- `Course.fee`(원, 기본 0) — 수강료 0 인 수업은 결제할 수 없다.
- 주문 해석기 `booking:<예약 id>` — 신청(`requested`) 예약만, 금액은 수업 수강료.
- 구독자 `demo.booking_paid` — `payments.payment.paid` → 예약 확정(확정 메일은 알림 큐에 쌓는다). 다시 배달돼도 한 번. 승인 뒤 만료된 예약도 확정, 취소된 예약은 두고 사람이 판단한다.
- 환불: MCP 도구 `refund_payment`(`payments.refund`, `approval="human"`)는 제안만 만든다. 다른 직원이 웹 세션(최근 인증)에서 승인하면 동작 `payments.refund` 가 `request_refund(idempotency_key=<제안 id>)` 를 부른다. 같은 토큰으로 승인할 수 없고 자기 요청은 승인할 수 없다.

## 범위 밖

포트원 어댑터, 일할 계산(`prorate`), 정산(`SettlementPeriod`·`SettlementLine`), 가상계좌 데모, 정기결제·빌링키, 현금영수증·세금계산서, 결제수단 관리 화면.
