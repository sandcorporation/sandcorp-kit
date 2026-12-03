# commerce — 상품·재고·주문 (M15, `kit_commerce`)

상품·SKU·재고·주문의 원장을 키트 DB 가 갖고, 결제는 M9(`payments`)에 맡긴다. 설계 정본은 `docs/design.md` 「M15 상품·옵션·주문」이다. 이 문서는 지금 코드가 지키는 규약이고, 장바구니·옵션 축·채널·이행·취소·환불 정책은 뒤 티켓이 더한다(아래 「범위 밖」). 이벤트: `commerce.order.*`(spec/events.md).

## 모델

모두 `TenantScoped` 이고 교차 테넌트 FK 는 `save` 가 막는다. 부분 유일 인덱스는 MySQL 에 없어 일반 유일 제약만 쓴다. 기본 키는 ULID 문자열.

| 모델 | 칸 | 제약 |
|---|---|---|
| `Product` | `name`, `active`, `created_at` | |
| `Sku` | `product`(PROTECT), `name`(옵션 이름, 옵션 없는 상품은 빈 문자열), `price`(원, 정수), `stock`, `stock_revision`(재고가 바뀔 때마다 같은 UPDATE 에서 +1), `active` | `stock >= 0` CHECK(`kit_commerce_sku_stock`, 2차 안전망) |
| `Order` | `buyer_id`(주문한 주체), `status`, `subtotal`, `adjustment_total`(항상 0), `total`(= 둘의 합), `currency`(`KRW` 만), `payment_id`(결속된 M9 결제 id, FK 아님), `created_at` | (테넌트, `payment_id`) 유일 |
| `OrderLine` | `order`, `sku`, `product_name`·`option_name`·`unit_price`(주문 시점 스냅숏), `quantity` | (주문, SKU) 유일 |
| `StockMovement` | `order`, `sku`, `cause`(`sale`), `delta`, `dedupe_key`, `created_at` | (주문, SKU, 원인) 유일, (테넌트, `dedupe_key`) 유일. 덧붙이기 전용 — 고치기·지우기는 `ImmutableRow` |

금액은 통화 최소 단위 정수이고 서버가 SKU 가격에서 계산한다. 클라이언트가 보낸 금액은 보지 않는다.

## 전이표 — `Order.status`

`COMMERCE`(`sandcorp_kit.core.transitions.StateMachine`) 한 곳에서만 상태를 쓴다(조건부 UPDATE). 표는 [`vectors/commerce/transitions.json`](../vectors/commerce/transitions.json).

| 상태 | kind | 들어오는 간선 |
|---|---|---|
| `pending_payment` | open | 생성(초기) |
| `paid` | open | `pay` |
| `fulfilled` | done | `fulfill` |
| `cancelled` | open | `cancel` |
| `refund_required` | open | `oversold`, `late_pay` |
| `refunded` | done | `refund` |

| 간선 | 출발 → 도착 | 조건 |
|---|---|---|
| `pay` | `pending_payment` → `paid` | `payment_id IS NULL`(결제 결속) |
| `oversold` | `pending_payment` → `refund_required` | `payment_id IS NULL`(결제 결속) |
| `late_pay` | `cancelled` → `refund_required` | `payment_id IS NULL`(결제 결속, 재고 차감 없음) |
| `cancel` | `pending_payment` → `cancelled` | |
| `fulfill` | `paid` → `fulfilled` | |
| `refund` | `paid`·`refund_required` → `refunded` | |

끝(done) 상태 `fulfilled`·`refunded` 에서 나가는 간선은 없다. `cancelled` 가 open 인 까닭은 취소 뒤 늦게 성공한 결제(`late_pay`)가 이 상태에서 나가기 때문이다. 표 밖 이동은 `IllegalTransition`(`Conflict`). 이 판에서 서비스 함수가 쓰는 간선은 `pay`·`oversold`·`late_pay` 이고, `cancel`·`fulfill`·`refund` 는 표에만 있다.

## 주문 만들기 — `create_order(principal, lines, *, currency="KRW")`

줄은 `{"sku": <SKU id>, "quantity": <양의 정수>}`. 스코프 `commerce.order` 가 필요하다. 한 트랜잭션 안에서:

1. 통화가 `KRW` 가 아니면 `Rejected`(`unsupported_currency`).
2. 줄이 없으면 `Rejected`(`required`). 수량이 양의 정수가 아니면(0·음수·정수 아님·`bool`) `Rejected`(`invalid_quantity`).
3. 같은 SKU 줄은 **한 줄로 합산**한다(처음 나온 순서). 재고 확인·`OrderLine`·뒤의 차감이 합산 수량을 쓴다.
4. SKU 가 없거나 `active` 가 아니거나 상품이 `active` 가 아니면 `Rejected`(`sku_unavailable`), 재고가 모자라면 `Rejected`(`out_of_stock`). 이때는 확인만 하고 재고를 예약하지 않는다.
5. `Order`(`pending_payment`)·`OrderLine`(스냅숏)을 쓰고, 감사 `commerce.order.created` 와 이벤트 `commerce.order.created` 를 같은 트랜잭션에 쓴다.

## 결제 연결 — `order_ref = "ord:<주문 id>"`

M9 해석기(`@order_resolver("ord")`)가 `resolve_order(principal, ident)` 로 `Order(amount=order.total, name, currency)` 를 돌려준다. 스코프 `commerce.order` 가 필요하고, 주문 소유자(`buyer_id`)이거나 `commerce.order.manage` 를 가진 주체만 결제할 수 있다(남의 주문은 `NotPermitted`). 없는 주문은 `NotFound`, `pending_payment` 가 아닌 주문은 `Conflict`(`order_not_payable`). 이름은 첫 줄의 상품명이고 줄이 여럿이면 「… 외 N건」, 100자로 자른다.

## 결제 승인 구독자 — `payments.payment.paid`

group `commerce.order_paid`. 이 모듈은 M9 `Payment` 를 읽기만 한다.

- `order_ref` 가 `ord:` 로 시작하지 않으면 아무것도 하지 않고 끝낸다(`ProcessedEvent` 만 남는다).
- 결제 id 가 없으면 `NeedsHuman`. 결제가 없거나 사건의 `order_ref` 와 다르거나 주문이 없으면 `NeedsHuman`.
- 사건·`Payment`·`Order` 의 테넌트가 같지 않으면 `NotPermitted`.
- `Payment.amount`·`currency` 가 `Order.total`·`currency` 와 다르면 `NeedsHuman`(차감 없음).
- 잠금 순서는 `Payment` → `Order`. 교착·잠금 시간 초과(`OperationalError`)는 재고 부족과 구별해 `Transient` 로 돌려 사건을 다시 배달한다.
- **세이브포인트 하나** 안에서 `pay`(결제 결속) → SKU id 순 조건부 차감(`UPDATE sku SET stock = stock - q, stock_revision = stock_revision + 1 WHERE id = ? AND stock >= q`) → `StockMovement`(`sale`, `delta = -q`, `dedupe_key = <결제>:sale:<SKU>`)를 쓴다. 한 SKU 라도 UPDATE 가 0행이면 세이브포인트까지만 되돌려 앞선 차감·기록·`pay` 가 모두 0 으로 돌아가고, 같은 주문에 `oversold`(결제 결속)를 걸어 `refund_required` 로 옮긴다.
- 세이브포인트 밖에서 함께 커밋한다: 주문 전이·감사(운영 알림 포함)·`commerce.order.*` Outbox 행·`ProcessedEvent`.
- `pay` 가 0행이면 주문을 다시 읽어 가른다: ⓐ `payment_id` 가 이 결제와 같다 → 같은 결제가 이미 반영됨, 조용히 끝 / ⓑ `cancelled` → `late_pay`(재고 그대로, 운영 알림, `commerce.order.late_paid`) / ⓒ 다른 결제가 이미 묶여 있다 → 주문은 그대로, 운영 알림만(`commerce.order.payment_conflict`) / ⓓ 그 밖 → `NeedsHuman`.
- 운영 알림은 감사 행과 운영 로그(`sandcorp_kit.ops`)이고 업무 쓰기와 같은 트랜잭션에 쓰되 **오류로 던지지 않는다**. 키트는 환불을 시작하지 않는다.

같은 결제 사건이 두 번 와도 재고는 한 번만 준다. `ProcessedEvent`·`pay` 의 `payment_id IS NULL` 조건·`StockMovement` 유일 제약이 겹쳐 막는다.

## 이벤트

[`events.md`](../events.md) 「커머스 사건」. 이 판에서 발행하는 것: `created`·`paid`·`oversold`·`late_paid`. `fulfilled`·`cancelled`·`refunded` 는 이름만 선언돼 있다.

## 업무 감사

`audit` 앱이 설치된 구성에서만 쓴다(없으면 건너뛴다). 대상 종류 `order`. 행동: `commerce.order.created`·`commerce.order.paid`·`commerce.order.oversold`·`commerce.order.late_paid`, 운영 알림 `commerce.order.oversold`·`commerce.order.late_paid`·`commerce.order.payment_conflict`.

## 스코프·권한

| 스코프 | 허용 |
|---|---|
| `commerce.order` | 주문 만들기, 내 주문 결제 |
| `commerce.order.manage` | 남의 주문 결제(운영자) |

## 오류

| 종류 | 경우 |
|---|---|
| `Rejected` | 수량이 양의 정수가 아님·줄 없음·SKU 없음/비활성·재고 부족·통화 |
| `NotFound` | 없는 주문(해석기) |
| `Conflict` | 결제할 수 없는 상태의 주문, 표 밖 전이(`IllegalTransition`) |
| `NotPermitted` | 남의 주문, 사건·결제·주문 테넌트 불일치 |
| `NeedsHuman` | 금액·통화 불일치, 결제·주문 없음, 결속 충돌 |
| `Transient` | 교착·잠금 시간 초과 |

## 시험·벡터

- [`vectors/commerce/transitions.json`](../vectors/commerce/transitions.json) — `COMMERCE.as_table()`. 시험은 표 모양 일치, 모든 간선의 성공·거부, 끝 상태에서 나가는 간선 0, `kinds` 가 `Order.status` 선택지와 같음을 본다.
- 서비스(`create_order`)·해석기·구독자(성공·재전달·ⓐ–ⓓ·초과 판매·테넌트·금액·`Transient`)는 `django/tests/test_commerce_*.py`, 데모 시나리오는 `django/example/tests/`. 모두 `fake` 어댑터로 돈다.

## 데모(booking-settlement)

상품 하나(옵션 없음, SKU 하나) → 주문 → fake 결제 → 주문 `paid`·재고 감소·재고 기록. 같은 결제 사건을 다시 배달해도 재고는 그대로, 수량 0·음수는 거부, 같은 SKU 두 줄은 한 줄로 합쳐진다.

## 범위 밖

이 판(C01)에 없는 것: 옵션 축·상품 관리, 장바구니, 재고 조정(`restock`), 채널 어댑터, 취소·이행·환불 서비스 함수와 환불 정책 훅·환불 완료 구독자, HTTP·관리 화면. 설계의 범위 밖(쿠폰·배송·다통화·세금·복식부기 등)은 `docs/design.md` 를 따른다.
