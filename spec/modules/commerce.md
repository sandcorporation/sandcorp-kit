# commerce — 상품·재고·주문 (M15, `kit_commerce`)

상품·SKU·재고·주문의 원장을 키트 DB 가 갖고, 결제는 M9(`payments`)에 맡긴다. 설계 정본은 설계 명세 「M15 상품·옵션·주문」이다. 이 문서는 지금 코드가 지키는 규약이고, 채널 어댑터는 뒤 티켓이 더한다(아래 「범위 밖」). 이벤트: `commerce.order.*`(spec/events.md).

## 모델

모두 `TenantScoped` 이고 교차 테넌트 FK 는 `save` 가 막는다. 부분 유일 인덱스는 MySQL 에 없어 일반 유일 제약만 쓴다. 기본 키는 ULID 문자열.

| 모델 | 칸 | 제약 |
|---|---|---|
| `Product` | `name`, `description`, `status`(`active`·`archived`), `cost`(원가, 비울 수 있음 — 읽기 스코프 `commerce.cost`), `created_at` | |
| `OptionAxis` | `product`, `name`, `position`(0부터) | (상품, 이름) 유일, (상품, 위치) 유일, `position < 3` CHECK — 상품당 축 최대 3 |
| `OptionValue` | `axis`, `name` | (축, 이름) 유일 |
| `Sku` | `product`(PROTECT), `name`(옵션 이름, 옵션 없는 상품은 빈 문자열), `price`(원, 정수), `stock`, `stock_revision`(재고가 바뀔 때마다 같은 UPDATE 에서 +1), `active`, `combo_key`(고른 옵션 값 id 를 `/` 로 이은 조합 키, 옵션 없는 상품은 빈 문자열) | `stock >= 0` CHECK(`kit_commerce_sku_stock`, 2차 안전망), (상품, `combo_key`) 유일(`kit_commerce_sku_combo`) |
| `SkuValue` | `sku`, `value` | (SKU, 값) 유일 — 자동 M2M 표는 테넌트 범위가 아니라 명시 모델을 쓴다 |
| `Order` | `buyer_id`(주문한 주체), `status`, `subtotal`, `adjustment_total`(항상 0), `total`(= 둘의 합), `currency`(`KRW` 만), `payment_id`(결속된 M9 결제 id, FK 아님), `created_at` | (테넌트, `payment_id`) 유일 |
| `OrderLine` | `order`, `sku`, `product_name`·`option_name`·`unit_price`(주문 시점 스냅숏), `quantity` | (주문, SKU) 유일 |
| `StockMovement` | `order`(조정이면 비어 있을 수 있음), `sku`, `cause`(`sale`·`adjust`·`restock`), `delta`(0 아님), `dedupe_key`, `actor`·`reason`(조정 때 쓴 주체·사유, 판매는 빈 문자열), `created_at` | (주문, SKU, 원인) 유일(`kit_commerce_movement_cause`), (테넌트, `dedupe_key`) 유일(`kit_commerce_movement_key`), `delta <> 0` CHECK. 덧붙이기 전용 — 고치기·지우기는 `ImmutableRow` |
| `Cart` | `owner_id`(로그인한 주체), `created_at` | (테넌트, `owner_id`) 유일(`kit_commerce_cart_user`) — 사용자 한 명에 테넌트당 하나 |
| `CartLine` | `cart`(삭제하면 줄도 삭제), `sku`(PROTECT), `quantity`, `created_at` | (장바구니, SKU) 유일(`kit_commerce_cartline_sku`), `quantity > 0` CHECK(`kit_commerce_cartline_qty`). 가격 칸이 없다 |

금액은 통화 최소 단위 정수이고 서버가 SKU 가격에서 계산한다. 클라이언트가 보낸 금액은 보지 않는다.

## 상품과 SKU

`catalog.py`. 모두 스코프 `commerce.product`(관리 명령의 `system` 주체는 스코프 없이 통과).

- `create_product(principal, *, name, description="", cost=None, axes=None, price=None, stock=0)` — 옵션 축은 이때 정한다(`axes=[{"name", "values": [...]}]`, 최대 3). 축이 없으면 `price`·`stock` 으로 조합 키가 빈 SKU 하나를 자동으로 만든다.
- `create_sku(principal, product_id, *, values, price, stock=0)` — `values` 는 `{축 이름: 값 이름}`, 모든 축에서 하나씩. 같은 조합은 한 번만: 서비스가 먼저 `duplicate_combination` 으로 거부하고, 동시 생성 경합은 유일 제약의 `IntegrityError` 를 같은 거부로 바꾼다.
- `archive_product`·`restore_product` — 상태 `archived` 상품은 주문을 받지 않는다. `set_sku_active` — 꺼진 SKU 도 같다. 둘 다 `create_order` 가 `sku_unavailable` 로 거부한다.
- 목록 `lists.PRODUCTS`(`ListSpec`) — 검색 `name`·`description`, 필터 `status`·`cost`, 정렬 `name`·`created_at`·`status`·`cost`(기본 `name`). `cost` 는 `commerce.cost` 가 없으면 출력·검색·필터·정렬에서 빠지고, 필터·정렬에 쓰면 400 `invalid_filter`.

입구(모두 같은 서비스를 부른다):

| 입구 | 길 |
|---|---|
| HTTP | `commerce_urls(principal_of)` — `GET·POST products`, `GET products/{id}`, `POST products/{id}/archive`·`restore`·`skus`, `POST skus/{id}/active`. 본문의 `cost` 는 `commerce.cost` 를 가진 주체에게만. [`openapi/commerce.yaml`](../openapi/commerce.yaml) |
| 관리 명령 | `kit_commerce product add·list·archive·restore`, `kit_commerce sku add·active` (`--tenant` 필수, `system` 주체) |
| 관리 화면 | `django.contrib.admin` 이 설치돼 있으면 읽기 전용 목록(추가·고치기·지우기 없음, 원가 칸 제외) |
| 데모 | `demo_seed` 가 교재(학년·권 두 축, SKU 4개)와 볼펜(옵션 없음)을 만든다 |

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

끝(done) 상태 `fulfilled`·`refunded` 에서 나가는 간선은 없다. `cancelled` 가 open 인 까닭은 취소 뒤 늦게 성공한 결제(`late_pay`)가 이 상태에서 나가기 때문이다. 표 밖 이동은 `IllegalTransition`(`Conflict`). 코드가 쓰는 간선은 `pay`·`oversold`·`late_pay`(결제 승인 구독자), `refund`(환불 완료 구독자), `cancel`·`fulfill`(아래 「취소·이행·조회」)이다.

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
- 운영 알림은 감사 행과 운영 로그(`sandcorp_kit.ops`)이고 업무 쓰기와 같은 트랜잭션에 쓰되 **오류로 던지지 않는다**. 키트는 환불을 시작하지 않는다(아래 「초과 판매」).

같은 결제 사건이 두 번 와도 재고는 한 번만 준다. `ProcessedEvent`·`pay` 의 `payment_id IS NULL` 조건·`StockMovement` 유일 제약이 겹쳐 막는다.

## 초과 판매·늦은 결제·추가 결제

결제 승인 구독자가 만나는 세 경우는 모두 같은 길로 간다: 주문을 바꾸거나(`oversold`·`late_pay`) 그대로 두고(추가 결제), 감사 행과 운영 로그를 남기고, 전이·감사·`commerce.order.*` 행·`ProcessedEvent` 를 한 트랜잭션에 커밋한다. 알림은 오류로 던지지 않는다.

| 경우 | 주문 | 재고 | 알림 행동 |
|---|---|---|---|
| 차감 UPDATE 가 0행(초과 판매) | `pending_payment` → `refund_required`(결제 결속) | 세이브포인트까지 되돌려 그대로, `sale` 기록 0 | `commerce.order.oversold` |
| 취소된 주문에 결제가 늦게 도착 | `cancelled` → `refund_required`(결제 결속) | 그대로 | `commerce.order.late_paid` |
| 이미 다른 결제가 묶인 주문에 또 결제 | 그대로 | 그대로 | `commerce.order.payment_conflict` |

- 초과 판매는 SKU 가 둘 이상일 때 뒤쪽 SKU 가 모자라면 앞쪽 차감도 함께 되돌린다. 바깥 트랜잭션 안에서 불려도 같다(세이브포인트).
- **키트는 환불을 시작하지 않는다.** `Refund` 행도 PG 호출도 만들지 않는다. 운영자가 M9 환불 도구(`request_refund`)로 전액을 돌려준다. 재고는 자동으로 돌아오지 않고 운영자가 `restock` 조정으로 복구한다.

## 환불

### 정책 훅 — M9 `request_refund` 가 부른다

M9 에는 일반 확장 지점이 있다(`payments/policy.py`, 이름 붙여 등록하는 `(payment, amount) -> None` 검사). `request_refund` 가 결제 행을 잠근 같은 트랜잭션 안에서 새 `Refund(reserved)` 를 만들기 **전에** 부르고, 같은 멱등 키의 재요청에는 부르지 않는다. 던지면 `Refund` 행도 PG 호출도 없다. M9 는 주문 종류를 모르고, 이 모듈이 `commerce` 정책을 등록한다. 정책은 **검사만 하고 쓰지 않는다**.

`order_ref` 가 `ord:` 인 결제에만 적용된다:

| 조건 | 결과 |
|---|---|
| 금액이 결제 금액과 다름(부분 환불) | `Rejected`(필드 `amount`, 코드 `full_refund_only`) |
| 주문이 없음 | `RefundNotAllowed`(`reason=order_missing`) |
| 결제·주문 테넌트가 다름 | `NotPermitted` |
| 주문에 결제가 아직 묶이지 않음(결제 사건보다 앞선 환불) | `RefundNotAllowed`(`reason=order_unbound`) |
| 결속된 결제이고 주문이 `paid`·`refund_required` | 통과 |
| 결속된 결제이고 주문이 `fulfilled`·`refunded` | `IllegalTransition`(`Conflict`) |
| 결속된 것과 다른 결제(추가 결제) | 전액이면 통과, 주문은 그대로 |

거절은 모두 PG 호출 전이고 `Refund` 행이 0 이다. 환불 `failed` 는 주문을 바꾸지 않으며 같은 결제에 다시 요청할 수 있다. PG 에는 성공했는데 응답이 사라지면 같은 멱등 키로 다시 요청해 PG 취소가 정확히 한 번만 나간다.

### 환불 완료 구독자 — `payments.refund.completed`

group `commerce.order_refunded`. 결제를 잠근 뒤 주문을 잠그고(결제 → 주문):

- 결제가 `ord:` 가 아니면 아무것도 하지 않는다. 결제 id 가 없거나 결제·주문이 없으면 `NeedsHuman`.
- 사건·결제·주문의 테넌트가 다르거나, 주문에 결속된 결제가 없거나(`payment_id` NULL), 결속된 것과 다른 결제(추가 결제)의 환불이면 **주문을 바꾸지 않고** 운영 로그와 감사 `commerce.order.refund_skipped`(`reason`: `tenant_mismatch`·`order_unbound`·`extra_payment`)만 남긴다.
- 결속된 결제이고 주문이 이미 `refunded` 면 조용히 끝(재전달 멱등).
- 주문이 `paid`·`refund_required` 도 `refunded` 도 아니면 `NeedsHuman`.
- 그 결제의 `completed` 환불 금액 합이 결제 금액과 같을 때만 `refund` 간선(`paid`·`refund_required` → `refunded`)을 걸고, 감사 `commerce.order.refunded` 와 이벤트 `commerce.order.refunded` 를 같은 트랜잭션에 쓴다. 합이 다르면 `NeedsHuman`. 순서 어긋남을 `Transient` 재시도로 풀지 않는다.
- 재고는 건드리지 않는다.

### 잠금 순서

환불 정책 훅은 결제 → 주문 순으로 잠그고 트랜잭션이 끝날 때까지 쥔다. 이행(`fulfill`)은 주문 → 그 결제의 환불 행(`reserved`·`requested`·`unknown`·`completed`) 순으로 잠금 읽기를 한다. 결제 → 주문 → 환불 행의 한 방향이라 고리가 없다. 환불 완료 구독자도 결제 → 주문이다.

경로별 잠금 순서(한 줄씩):

| 경로 | 순서 |
|---|---|
| 환불 정책 훅 | 결제 → 주문 |
| 결제 승인 구독자 | 결제 → 주문 → SKU |
| 환불 완료 구독자 | 결제 → 주문 |
| `fulfill` | 주문 → 환불 행(잠금 읽기). `Payment` 는 잠그지 않는다 |
| `cancel` | 주문 |

`fulfill` 은 주문을 잠근 뒤에 환불 행을 읽으므로, 환불 훅이 먼저 주문을 쥐고 있으면 그 환불이 끝나길 기다렸다가 예약된 환불 행을 보고 거부하고, 이행이 먼저면 훅이 `fulfilled` 를 보고 PG 호출 전에 거부한다. `cancel`·`fulfill` 이 결제를 잠그면 훅(결제 → 주문)과 거꾸로 서서 교착하므로 잠그지 않는다.

## 취소·이행·조회 — `cancel`·`fulfill`·`orders_of`·`get_order`

| 함수 | 동작 |
|---|---|
| `cancel(principal, order_id)` | `pending_payment` → `cancelled`. 주문자 본인 또는 `commerce.order.manage`. 남의 주문은 `NotFound`(있는지도 알리지 않는다). 결제된 주문(`paid` 등)은 `IllegalTransition`(`Conflict`) — 환불은 M9 도구다. 재고는 결제 승인 때만 움직이므로 되돌릴 것이 없다 |
| `fulfill(principal, order_id)` | `paid` → `fulfilled`. `commerce.order.manage` 만(없으면 403). 주문을 잠근 뒤 묶인 결제의 환불 행 중 `reserved`·`requested`·`unknown`·`completed` 가 하나라도 있으면 `Conflict`(`extra.reason = refund_in_progress`). `failed` 환불만 있으면 이행된다 |
| `orders_of(principal)` | 조회 범위. `commerce.order` 필요. `commerce.order.manage`(와일드카드 포함)·`system` 주체는 문맥 테넌트의 모든 주문, 아니면 내 주문만. 다른 테넌트의 주문은 어느 쪽에도 없다 |
| `get_order(principal, order_id)` | 범위 안의 주문 하나. 범위 밖(남의 주문·다른 테넌트)은 `NotFound` |

주문 해석기(`resolve_order`)는 `pending_payment` 가 아닌 주문을 `OrderNotPayable` 로 거부한다 — 취소·이행·환불 대기·환불된 주문은 새 결제를 시작할 수 없다. `commerce.order.manage` 는 두 마디 이상이라 `require` 가 받지 않으므로 `core.scopes.covers` 로 와일드카드를 따져 비교하고, 없으면 `audit.security.deny` 로 403 을 낸다.

이행 뒤 환불은 환불 정책 훅이 `IllegalTransition` 으로 PG 호출 전에 막는다(위 「정책 훅」). 환불이 걸린 주문의 이행과 이행된 주문의 환불은 어느 쪽이 먼저든 둘 다 성공하지 않는다.

HTTP(로그인 필요 → 아니면 401, `commerce.order` 없으면 403):

| 경로 | 동작 |
|---|---|
| `GET /kit/commerce/orders` | 목록(`ListSpec` — 필터 `status`(`exact`·`in`)·`buyer_id`, 정렬 `created_at`·`total`·`status`, 기본 `-created_at`). 내 주문, 운영자는 테넌트 전체 |
| `GET /kit/commerce/orders/{id}` | `{id, status, total, currency, buyer, payment, created_at, lines}`. 남의 주문은 404 |
| `POST /kit/commerce/orders/{id}/cancel` | 200 `{id, status, total, currency}`. 결제된 주문은 409, 남의 주문은 404 |
| `POST /kit/commerce/orders/{id}/fulfill` | 200 `{id, status, total, currency}`. 운영자만(아니면 403), 환불이 걸렸거나 `paid` 가 아니면 409 |

관리 명령: `kit_commerce order list --tenant <slug> [--status <상태>]`, `kit_commerce order cancel|fulfill --tenant <slug> --id <주문 id>`(`system` 주체 = 운영자). 실패는 `CommandError`. 관리 화면(admin)은 두지 않는다.

## 재고 — 쓰는 곳은 `stock.py` 하나

`Sku.stock` 을 바꾸는 코드는 `commerce/stock.py` 밖에 없다. 판매 차감·운영자 조정 모두 같은 한 줄을 지난다.

- **1차 보장은 조건부 UPDATE**: `UPDATE sku SET stock = stock + :d, stock_revision = stock_revision + 1 WHERE id = :id [AND stock >= -:d]`. 줄이는 쪽만 조건이 붙고, 0행이면 SKU 가 없는 것(`NotFound`)이거나 재고 부족(`OutOfStock`)이다. `stock >= 0` CHECK 는 2차 안전망이다.
- 여러 SKU 를 한 번에 줄이면 SKU id 오름차순으로 UPDATE 한다(`deduct`). 같은 순서로 잠그니 판매끼리는 교착이 나지 않는다.
- **교착·잠금 시간 초과는 재고 부족이 아니다.** PostgreSQL sqlstate `40P01`·`40001`·`55P03`, MySQL 오류 `1213`·`1205` 는 트랜잭션 통째로 다시 시도한다(`retrying`, 최대 3번). 시도가 바닥났거나 바깥 트랜잭션 안이라 다시 열 수 없으면 `Transient`. 재고 부족(0행)은 다시 시도하지 않고, 구독자에서는 `oversold`, 조정에서는 `Rejected`(`delta`·`out_of_stock`)가 된다.
- 판매 차감은 결제 승인 구독자가 부른다(위 절). 환불 뒤 재고 복구는 자동으로 일어나지 않는다 — 운영자가 `restock` 조정으로 한다.

### 운영자 조정 — `adjust_stock(principal, sku_id, delta, *, reason, restock=False, order_id=None, dedupe_key=None)`

스코프 `commerce.stock`(관리 명령의 `system` 주체는 스코프 없이 통과).

- `delta` 는 0 이 아닌 정수(`bool` 불가). `restock=True` 는 늘리는 수량만(`invalid_delta`). 원인은 `adjust`(늘림·줄임) 또는 `restock`.
- `reason` 은 비어 있지 않은 문자열, 200자 이하(`required`·`too_long`).
- `dedupe_key`(1~191자, 없으면 서버가 만든다)를 주면 같은 요청을 다시 보내도 한 번만 반영되고 처음 장부 줄이 돌아온다. 같은 키로 SKU·수량·원인이 다르면 `Conflict`. 같은 키의 동시 요청은 유일 제약이 가르고 진 쪽의 차감은 되돌아간다.
- 재고 변경·`StockMovement`·감사가 한 트랜잭션이다. 모두 `actor`(주체 사용자 id)와 `reason` 을 남긴다.
- 목록 `lists.STOCK_MOVEMENTS`(`ListSpec`) — 검색 `reason`·`actor`, 필터 `sku`(정확·`in`)·`order`·`cause`(정확·`in`), 정렬 `created_at`·`delta`·`cause`(기본 `-created_at`). 스코프 `commerce.stock` 이 필요하다.

입구(모두 같은 서비스를 부른다):

| 입구 | 길 |
|---|---|
| HTTP | `POST skus/{id}/stock` 본문 `{delta, reason, restock?, dedupe_key?}` → 201 장부 줄, `GET stock-movements`(목록 규약). [`openapi/commerce.yaml`](../openapi/commerce.yaml) |
| 관리 명령 | `kit_commerce stock adjust --tenant T --sku ID --delta N --reason R [--restock] [--key K]`, `kit_commerce stock list --tenant T [--sku ID]` (`system` 주체). 오류는 `CommandError("<code>: …")` |
| 관리 화면 | 변동 장부 읽기 전용 목록(추가·고치기·지우기 없음) |
| 데모 | 원장(`director`)이 볼펜 재고를 조정하고 장부 목록에서 본다. 강사(`teacher`)는 403 |

## 이벤트

[`events.md`](../events.md) 「커머스 사건」. 발행하는 것: `created`·`paid`·`oversold`·`late_paid`·`refunded`·`fulfilled`·`cancelled`. `fulfilled`·`cancelled` 는 전이와 같은 트랜잭션 안에서 낸다.

## 업무 감사

`audit` 앱이 설치된 구성에서만 쓴다(없으면 건너뛴다). 대상 종류 `order`(재고 조정은 `sku`). 행동: `commerce.order.created`·`commerce.order.paid`·`commerce.order.oversold`·`commerce.order.late_paid`, `commerce.order.refunded`(환불 완료 구독자), `commerce.order.cancelled`·`commerce.order.fulfilled`(변경 `status` 전·후), 운영 알림 `commerce.order.oversold`·`commerce.order.late_paid`·`commerce.order.payment_conflict`, 반영하지 않은 환불 `commerce.order.refund_skipped`(대상 종류 `payment`, 메타 `reason`·`order_ref`·`order_status`). 재고 조정은 `commerce.stock.adjust`·`commerce.stock.restock`(대상 `sku`, 변경 `stock` 전·후와 `reason`).

## 스코프·권한

| 스코프 | 허용 |
|---|---|
| `commerce.order` | 주문 만들기, 내 주문 결제, 내 장바구니 |
| `commerce.order.manage` | 남의 주문 결제·취소·조회, 주문 이행, 테넌트 전체 주문 목록(운영자). 와일드카드(`commerce.*`)도 포함 |
| `commerce.product` | 상품·옵션·SKU 만들기·보관·켜고 끄기, 상품 목록·조회 |
| `commerce.cost` | 상품 원가 `cost` 읽기 |
| `commerce.stock` | 재고 조정(`adjust`·`restock`)과 변동 장부 읽기 |

## 오류

| 종류 | 경우 |
|---|---|
| `Rejected` | 부분 환불 시도(필드 `amount`·`full_refund_only`), 수량이 양의 정수가 아님·줄 없음·SKU 없음/비활성·재고 부족·통화, 장바구니: `invalid_quantity`(필드 `quantity`)·`required`(필드 `sku`)·`empty_cart`(필드 `lines`), 상품 관리: `required`·`too_long`·`invalid_amount`·`too_many_axes`·`duplicate`(축·값 이름 겹침)·`no_options`·`axes_mismatch`·`unknown_value`·`duplicate_combination`. 보관된 상품·꺼진 SKU 는 `sku_unavailable`. 재고 조정: `invalid_delta`·`out_of_stock`(필드 `delta`), `required`·`too_long`(필드 `reason`), `invalid_key`(필드 `dedupe_key`) |
| `NotFound` | 없는 주문(해석기), 남의 주문·다른 테넌트의 주문(조회·취소), 없는 상품·SKU, 장바구니에 없는 줄(남의 줄 포함) |
| `Conflict` | 결제할 수 없는 상태의 주문, 표 밖 전이(`IllegalTransition` — 환불 훅의 `fulfilled`·`refunded`, 결제된 주문의 취소, 이행 두 번 포함), 환불이 걸린 주문의 이행(`extra.reason = refund_in_progress`), 같은 `dedupe_key` 로 다른 내용의 재고 조정, 환불 훅의 `RefundNotAllowed`(`order_unbound`·`order_missing`) |
| `NotPermitted` | 남의 주문 결제, `commerce.order.manage` 없는 이행, 사건·결제·주문 테넌트 불일치, `commerce.stock` 없는 재고 조정 |
| `NeedsHuman` | 금액·통화 불일치, 결제·주문 없음, 결속 충돌, 환불 완료 합계가 결제 금액과 다름·`paid`·`refund_required` 가 아닌 주문의 환불 완료 |
| `Transient` | 교착·잠금 시간 초과(재시도가 바닥난 재고 쓰기 포함) |

## 장바구니 — `cart.py`

로그인한 주체 한 명에 테넌트당 하나(비로그인 장바구니 없음). 모든 함수는 스코프 `commerce.order` 가 필요하고 호출자 자신의 장바구니만 본다 — 줄은 SKU id 로 가리키므로 남의 줄·다른 테넌트의 SKU 는 `NotFound` 다. 가격·재고는 담을 때 보지 않고 저장도 하지 않는다(재고를 잡지 않는다). 가격은 주문 시점의 SKU 가격이다.

| 함수 | 동작 |
|---|---|
| `lines_of(principal)` | 담은 순서의 줄. 장바구니가 없으면 빈 목록 |
| `add_item(principal, sku_id, quantity)` | 담는다. 이미 있는 SKU 면 수량을 더한다. 보관된 상품·꺼진 SKU 는 `sku_unavailable`(필드 `sku`) |
| `set_quantity(principal, sku_id, quantity)` | 수량을 바꾼다. 줄이 없으면 `NotFound` |
| `remove_item(principal, sku_id)` | 줄을 지운다. 줄이 없으면 `NotFound` |
| `clear(principal)` | 비우고 지운 줄 수를 돌려준다 |
| `checkout(principal)` | 한 트랜잭션에서 `create_order` 를 그대로 부르고 줄을 지운다. 주문이 거부되면(재고 부족·꺼진 SKU 등) 장바구니는 그대로고 주문도 없다. 빈 장바구니는 `empty_cart`(필드 `lines`) |

수량 규칙은 `create_order` 와 같다: 양의 정수, `bool` 거부, 더한 합도 `2147483647` 이하(필드 `quantity`, 코드 `invalid_quantity`).

HTTP(스코프 `commerce.order`, 로그인 필요 → 아니면 401, 스코프 없으면 403):

| 경로 | 동작 |
|---|---|
| `GET /kit/commerce/cart` | `{"lines": [...], "total": N}`. 줄: `sku`·`product`·`option`·`unit_price`(지금 가격)·`quantity`·`amount`·`available` |
| `DELETE /kit/commerce/cart` | 비운다 → 204 |
| `POST /kit/commerce/cart/items` | `{sku, quantity}` 담기 → 201 + 장바구니 |
| `POST /kit/commerce/cart/items/{sku}` | `{quantity}` 수량 변경 → 200 + 장바구니 |
| `DELETE /kit/commerce/cart/items/{sku}` | 줄 지우기 → 204 |
| `POST /kit/commerce/cart/checkout` | 주문하기 → 201 `{id, status, total, currency}` |

## 시험·벡터

- [`vectors/commerce/transitions.json`](../vectors/commerce/transitions.json) — `COMMERCE.as_table()`. 시험은 표 모양 일치, 모든 간선의 성공·거부, 끝 상태에서 나가는 간선 0, `kinds` 가 `Order.status` 선택지와 같음을 본다.
- 서비스(`create_order`)·해석기·구독자(성공·재전달·ⓐ–ⓓ·초과 판매·테넌트·금액·`Transient`)는 `django/tests/test_commerce_*.py`, 데모 시나리오는 `django/example/tests/`. 모두 `fake` 어댑터로 돈다.
- 재고(`test_commerce_stock.py`): 조건부 UPDATE·SKU id 순서·`stock_revision`, 조정 성공·거부(0·bool·`restock` 음수·사유·키 길이·재고 부족), 같은 키 재전송·충돌, 감사, 목록, HTTP·관리 명령 입구, 교착 분류·재시도 규칙. 데모 시나리오는 `example/tests/test_commerce_stock_scenario.py`.
- 동시성(`test_commerce_stock_race.py`): 실제 PostgreSQL·MySQL 에서 두 연결을 `Barrier` 로 맞춘다(SQLite 는 건너뜀). 마지막 한 개를 두고 판매 둘이 다투면 하나만 차감, 판매와 조정이 다투면 하나만 통과, 같은 키 두 요청은 한 번만 반영, SKU 를 반대 순서로 잠가 낸 실제 교착은 다시 시도해 둘 다 끝나고 시도가 없으면 `Transient`(재고 부족 아님), 재고 부족은 다시 시도하지 않는다.

- 초과 판매(`test_commerce_oversold.py`): 전이·감사·`ProcessedEvent` 가 함께 커밋, 둘째 SKU 부족 시 첫 SKU 되돌림·`sale` 0, 환불 시작 없음, 늦은 결제·추가 결제 알림. 환불 훅·구독자(`test_commerce_refund_hook.py`): 훅의 통과·거절 전부(부분·미결속·`fulfilled`·`refunded`·추가 결제·타 테넌트·멱등 재요청에는 호출 안 됨), 구독자의 닫기·재전달·건너뜀·`NeedsHuman`, `failed` 뒤 재요청, 응답 유실 뒤 같은 키로 PG 취소 1회, M9 재조회의 `unknown` 환불 알림(결제 `paid` 포함)·24시간 미만은 알리지 않음. 동시성(`test_commerce_refund_race.py`): PostgreSQL·MySQL 에서 훅이 주문 잠금을 트랜잭션 끝까지 쥠, 같은 결제의 환불 요청 둘이 한 줄로 서서 하나만 예약, 바깥 트랜잭션 안의 세이브포인트 되돌림. 데모 시나리오는 `example/tests/test_commerce_refund_scenario.py`.
- 취소·이행·조회(`test_commerce_order_actions.py`): 취소(주문자·운영자·남의 주문·결제된 주문·두 번·`resolve_order` 거부), 이행(운영자만·`reserved`·`requested`·`unknown`·`completed` 환불은 거부·`failed` 는 이행·두 번·결제 없는 주문), 이행 뒤 환불의 훅 거부, 일곱 사건이 전이와 한 트랜잭션에 나가고 롤백되면 남지 않음, 목록·조회 범위(내 주문·운영자 전체·다른 테넌트·필터·`NotFound`), HTTP·관리 명령 입구의 성공·거부. 동시성(`test_commerce_order_race.py`): PostgreSQL·MySQL 에서 결제 승인 × 취소(두 순서와 동시), 서로 다른 결제 둘이 한 주문에 승인, 이행 × 환불 요청(두 순서와 동시)을 두 연결로, `sleep` 없이 이벤트로 맞춘다. 데모 시나리오는 `example/tests/test_commerce_order_actions_scenario.py`.
- 장바구니(`test_commerce_cart.py`): 담기·합산·수량 변경·지우기·비우기, 수량 거부(0·음수·bool·문자열·한도), 살 수 없는 SKU, 스코프 없음, 남의 장바구니·다른 테넌트, DB 유일·CHECK 제약, 주문 시점 가격, 체크아웃 롤백(재고 부족·꺼진 SKU·주문 뒤 실패), 빈 장바구니, HTTP 입구 전부. 데모 시나리오는 `example/tests/test_commerce_cart_scenario.py`.

## 데모(booking-settlement)

교재(두 축·SKU 4개)·볼펜(옵션 없음)을 SKU 단위로 주문하고, 보관된 상품·꺼진 SKU 는 거부된다(`example/tests/test_commerce_catalog_scenario.py`). 상품 하나(옵션 없음, SKU 하나) → 주문 → fake 결제 → 주문 `paid`·재고 감소·재고 기록. 결제 사이에 재고가 줄어 모자라면 주문은 `refund_required` 로 가고 재고·장부는 그대로이며, 운영자가 M9 로 전액 환불하면 주문이 `refunded` 로 닫히고(재고는 그대로), 운영자가 `restock` 조정으로 복구한다. 이행된 주문·부분 환불은 환불 훅이 막는다. 강사(`teacher`)는 결제 대기 주문을 취소하고 내 주문만 보며(남의 주문은 404), 원장(`director`)은 테넌트 전체 주문을 보고 결제된 주문을 이행한다. 이행된 주문의 환불은 PG 호출 전에 막히고, 환불이 걸린 주문은 이행되지 않는다. 같은 결제 사건을 다시 배달해도 재고는 그대로, 수량 0·음수는 거부, 같은 SKU 두 줄은 한 줄로 합쳐진다.

## 범위 밖

이 판에 없는 것: 채널 어댑터, 자동 환불, 주문 관리 화면(admin). 설계의 범위 밖(쿠폰·배송·다통화·세금·복식부기 등)은 설계 명세를 따른다.
