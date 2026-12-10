# 이벤트

이름은 `<모듈>.<대상>.<과거형>`.

| 이름 | 본문 |
|---|---|
| `perm.role.changed` | `tenant_id`, `change`(`created`·`updated`·`assigned`·`unassigned`), `role`(키), `membership_id`(배정·해제만, 그 밖 null). 동기 신호 — 바꾼 트랜잭션 안에서 보낸다(spec/modules/perm.md) |
| `notify.message.sent` | `message`(대행사·메일 서버가 받음, `status=accepted`). 동기 신호 — 상태를 바꾼 트랜잭션 안(spec/modules/notify.md) |
| `notify.message.failed` | `message`, `error`(최종 실패 `status=failed`). 동기 신호 |
| `notify.message.delivered` | `message`(수신자 단말까지 전달, `status=delivered`). 동기 신호 |
| `jobs.run.failed` | `run`(`JobRun`, 하위·global 실행이 `failed`·`timeout` 으로 끝남). 동기 신호 — 상태를 바꾼 트랜잭션 안(spec/modules/jobs.md) |
| `ai.run.completed` | `run`(`AiRun`, 끝 상태 ok·refused·error·budget_exceeded). 동기 신호 — 정산(또는 한도 거부) 트랜잭션 안(spec/modules/ai.md 「흐름」). 대체 모델로 넘어가면 시도마다 한 번 |
| `ai.proposal.created` | `proposal`(`Proposal`, `pending` — 규칙 auto 자격이면 `approved`). 동기 신호 — 만든 트랜잭션 안(spec/modules/ai.md 「승인 큐」) |
| `ai.proposal.decided` | `proposal`(`approved`·`rejected`; `decision_kind` human 은 사람 결정, auto 는 규칙 자동 승인 — 만들 때 바로). 동기 신호 — 결정 트랜잭션 안 |
| `ai.proposal.executed` | `proposal`(`executed`·`failed`). 동기 신호 — 끝 상태를 쓴 트랜잭션 안 |
| `ai.rule.toggled` | `rule`(`Rule`), `by`(바꾼 user_id). 켜기/끄기·mode 가 바뀌었다. 동기 신호 — 바꾼 트랜잭션 안(spec/modules/ai.md 「자동화 규칙」) |
| `sheets.import.committed` | `job`(`ImportJob`, `status=committed`), `spec`(SheetSpec), `principal`(via=import). 동기 신호 — 확정 트랜잭션 안(spec/modules/sheets.md 「확정」) |

## 호환 — 동기 신호에서 `emit` 으로 (M0.2 ⑤)

11개 모두 `emit(name, payload=…, aggregate=…, signal=<기존 신호>, sender=…, signal_kwargs=…)` 로 낸다. `emit` 은 동기 신호를 **먼저**(인자 그대로, 같은 트랜잭션) 보내고, 그다음 구독 그룹마다 Outbox `core.event` 행 하나를 쓴다(spec/modules/core.md 「구독」). 그래서 공통으로:

- **롤백**: 업무 트랜잭션이 롤백되면 신호 수신자의 쓰기와 구독 행이 함께 없어진다. 구독자는 커밋 뒤에만 배달받는다.
- **payload**: id 만 — 개인정보·오류 원문은 봉투에 넣지 않는다(동기 신호에는 그대로 간다).
- **tenant**: 따로 적지 않으면 지금 문맥의 테넌트(`tenant_id` 는 그 pk).
- **벡터**: `spec/vectors/core/events/<이름>.json` — 경우(cases)마다 `signals`(sender·kwargs 의 모양, 옮기기 전에 찍음)와 `envelopes`(테넌트 null 여부·aggregate 모델·payload 키와 값 타입·actor 종류). 시험은 각 모듈의 `test_compat_vector_*`.

| 이름 | emit 자리 | 동기 신호 sender · kwargs | 봉투 `payload` ← 모델 인자 · `aggregate` | 발행 조건 · 같은 트랜잭션 안 순서 | tenant · actor |
|---|---|---|---|---|---|
| `perm.role.changed` | `perm/roles.py` `_changed` ← `assign_role`·`unassign_role`·`clone_role`(created)·`update_role` | `Role` · `tenant_id`, `change`, `role`, `membership_id` | kwargs 넷 그대로(`tenant_id`=`tenant.pk`, `role`=`role.key`, `membership_id`=`membership.pk` 또는 null) · `kit_perm.Role` | 역할을 바꾼 트랜잭션 안, 바꿀 때마다 한 번 | 인자 `tenant`(명시) · 없음 |
| `notify.message.sent` | `notify/delivery.py` `_accept` | `Message` · `message` | `message`=`message.pk` · `kit_notify.Message` | `accepted` 저장 직후, 상태 조회 예약(`schedule_status`)보다 먼저 | 문맥 · 없음 |
| `notify.message.failed` | `notify/delivery.py` `_fail` | `Message` · `message`, `error` | `message`=`message.pk`(`error` 원문은 봉투에 없음) · `kit_notify.Message` | `status=failed` 일 때만, `fall_back` 보다 먼저 | 문맥 · 없음 |
| `notify.message.delivered` | `notify/delivery.py` `StatusHandler.send` | `Message` · `message` | `message`=`message.pk` · `kit_notify.Message` | 대행사 조회가 `DELIVERED` 일 때, `delivered` 저장 트랜잭션 안 | 문맥 · 없음 |
| `jobs.run.failed` | `jobs/runner.py` `_finish` | `JobRun` · `run` | `run`=`run.pk` · `kit_jobs.JobRun` | 끝 상태 `failed`·`timeout` 을 쓴 트랜잭션 안(`ok` 는 없음) | **`run.tenant`** — 전역 실행이면 `tenant_id` null · 없음 |
| `ai.run.completed` | `ai/budget.py` `_completed` ← `reserve`(한도 거부 `budget_exceeded`)·`settle` | `AiRun` · `run` | `run`=`run.pk` · `kit_ai.AiRun` | 정산(또는 한도 거부) 트랜잭션 **안**, 커밋 전 — 신호가 구독 행보다 먼저. 대체 모델로 넘어가면 시도마다 | 문맥 · 없음 |
| `ai.proposal.created` | `ai/queue.py` `propose`·`propose_rule` | `Proposal` · `proposal` | `proposal`=`proposal.pk` · `kit_ai.Proposal` | 만든 트랜잭션 안. 규칙 auto 자격이면 바로 뒤에 `ai.proposal.decided` — 신호·구독 행 모두 created → decided 차례 | 문맥 · 요청자(`propose`) 또는 규칙 owner 실효 주체(`propose_rule`) |
| `ai.proposal.decided` | `ai/queue.py` `propose_rule`(auto)·`approve`·`reject` | `Proposal` · `proposal` | `proposal`=`proposal.pk` · `kit_ai.Proposal` | 결정 트랜잭션 안(`approve` 는 그 뒤 `execute`) | 문맥 · 결정한 주체(auto 는 규칙 owner 실효 주체) |
| `ai.proposal.executed` | `ai/queue.py` `_finish` | `Proposal` · `proposal` | `proposal`=`proposal.pk` · `kit_ai.Proposal` | 끝 상태 `executed`·`failed` 를 쓴 트랜잭션 안 | 문맥 · 없음 |
| `ai.rule.toggled` | `ai/rules.py` `set_rule` | `Rule` · `rule`, `by` | `rule`=`rule.pk`, `by`=`principal.user_id` 또는 `sub` · `kit_ai.Rule` | 켜기/끄기·mode 를 바꾼 트랜잭션 안, 감사 `rule.toggled` 뒤 | 문맥 · 바꾼 주체 |
| `sheets.import.committed` | `sheets/importing.py` `commit` | `ImportJob` · `job`, `spec`, `principal` | `job`=`job.pk` · `kit_sheets.ImportJob` | 확정(`finish` 전이) 뒤, 확정 트랜잭션 안 | 문맥 · 가져온 주체(via=import) |

## 저장소 사건 — `declare_event` 로 선언

위 표의 11개와 달리 동기 신호가 없다(처음부터 `emit`). 구독 그룹마다 Outbox `core.event` 행 하나를 쓰고, 구독자는 커밋 뒤에만 배달받는다. `payload` 는 id·purpose 만 — 파일 이름·키·서명 주소는 봉투에 넣지 않는다.

- `storage.file.ready` — `file`(`StoredFile` pk), `purpose`. `complete` 가 `pending → ready` 를 쓴 트랜잭션 안. aggregate `kit_storage.StoredFile`, actor 는 올린 주체(spec/modules/storage.md 「올리기」).
- `storage.file.deleted` — `file`, `purpose`. `delete_file`·`kit_storage_sweep` 이 `deleted` 를 쓴 트랜잭션 안. 정리(sweep)는 actor 없음.

## 문의함 사건 — `declare_event` 로 선언

동기 신호가 없다(처음부터 `emit`). 구독 그룹마다 Outbox `core.event` 행 하나를 쓰고, 구독자는 커밋 뒤에만 배달받는다. **`payload` 는 `id`(`Inquiry` pk) 뿐** — 이름·연락처·본문·종류는 봉투에 넣지 않는다(원문은 앱이 `privacy.reveal` 로 받는다). aggregate 는 `kit_inquiry.Inquiry`.

- `inquiry.inquiry.received` — `submit` 이 저장·감사를 쓴 트랜잭션 안(honeypot·입력 오류는 사건 없음). actor 는 접수한 회원(익명이면 없음).
- `inquiry.inquiry.answered` — `answer` 가 `open → answered` 를 쓴 트랜잭션 안. 메일 답장 `reply` 의 **첫 답장**도 같은 전이이므로 같은 사건이 한 번 나간다(같은 키 재호출·실패한 메일의 재전송은 전이가 없어 사건도 없다). actor 는 처리한 주체.
- `inquiry.inquiry.closed` — `close` 가 `→ closed` 를 쓴 트랜잭션 안. actor 는 닫은 주체.

접수 알림은 앱이 아니라 모듈의 구독자 `inquiry.notify`(그룹) 가 `received` 를 받아 직원에게 notify 한 건씩 쌓는다(`INQUIRY["NOTIFY"]` 가 있을 때만 — spec/modules/inquiry.md 「알림」). 같은 사건을 다시 배달받아도 알림은 받는 이마다 한 건이다.

## 결제 사건 — `declare_event` 로 선언

처음부터 `emit` 이다. `payload` 는 id·금액만 — PG 거래 id·영수증 주소·카드 정보는 넣지 않는다(spec/modules/payments.md).

- `payments.payment.paid` — `payment`(`Payment` pk), `order_ref`, `amount`, `currency`, `cancelled_amount`. 결제가 `paid` 로 쓰인 트랜잭션 안. aggregate `kit_payments.Payment`, `event_id = <결제>:paid:<판>` 이라 같은 사건은 한 번만 배달된다. actor 는 쓴 쪽의 주체(승인 요청이면 결제한 주체, 웹훅·주기 재조회가 쓰면 없음).
- `payments.payment.cancelled` — 같은 칸. 결제가 `cancelled`(전액 취소)로 쓰인 트랜잭션 안. `event_id = <결제>:cancelled:<판>`.
- `payments.refund.completed` — `refund`(`Refund` pk), `payment`, `amount`. 환불이 `completed` 로 쓰인 트랜잭션 안. aggregate `kit_payments.Refund`.
- `payments.settlement.closed` — `period`(`SettlementPeriod` pk), `key`, `lines`(정규 줄 수), `gross`·`refunded`·`fee`·`payout`(정규 줄 합계, 원). 기간이 `closed` 로 쓰인 트랜잭션 안. aggregate `kit_payments.SettlementPeriod`, `event_id = <기간>:closed` 라 한 번만 배달된다.

## 커머스 사건 — `declare_event` 로 선언

처음부터 `emit` 이다. `payload` 는 id·금액·통화만 — 상품명·구매자 정보는 넣지 않는다(spec/modules/commerce.md). aggregate 는 모두 `kit_commerce.Order`, `event_id = <주문>:<과거형>` 이라 같은 사건은 한 번만 배달된다.

- `commerce.order.created` — `order`(`Order` pk), `total`, `currency`. 주문이 만들어진 트랜잭션 안. actor 는 주문한 주체.
- `commerce.order.paid` — `order`, `payment`(`Payment` pk), `total`, `currency`. 결제 승인 사건을 받아 주문이 `paid` 로 쓰이고 재고가 차감된 트랜잭션 안(한 번만). actor 없음.
- `commerce.order.oversold` — 같은 칸. 결제는 됐지만 재고가 모자라 주문이 `refund_required` 로 쓰인 트랜잭션 안. 재고는 차감하지 않는다.
- `commerce.order.late_paid` — 같은 칸. 취소된 주문에 결제가 늦게 도착해 `refund_required` 로 쓰인 트랜잭션 안. 재고는 차감하지 않는다.
- `commerce.order.refunded` — `order`, `payment`, `total`, `currency`. 결속 결제가 전액 환불돼(`payments.refund.completed` 를 받아) 주문이 `refunded` 로 쓰인 트랜잭션 안. `event_id` 는 `<주문>:refunded`. 재고는 건드리지 않는다.
- `commerce.order.fulfilled` — `order`, `total`, `currency`. 운영자가 `paid` 주문을 `fulfilled` 로 쓴 트랜잭션 안(`event_id` = `<주문>:fulfilled`). actor 는 이행한 주체. 재고는 건드리지 않는다.
- `commerce.order.cancelled` — `order`, `total`, `currency`. `pending_payment` 주문이 `cancelled` 로 쓰인 트랜잭션 안(`event_id` = `<주문>:cancelled`). actor 는 취소한 주체. 재고는 건드리지 않는다.

## 문서 사건 — `declare_event` 로 선언

처음부터 `emit` 이다. `payload` 는 id·번호·종류·해시만 — 데이터 스냅숏(금액·이름)과 PDF 주소는 넣지 않는다(spec/modules/documents.md).

- `documents.document.issued` — `document`(`Document` pk), `type`, `number`, `sha256`. 문서가 `issued` 로 쓰인 트랜잭션 안(조건부 UPDATE 가 실제로 행을 바꾼 한 번만). aggregate `kit_documents.Document`, actor 는 발행한 주체(재시도 일꾼이 끝내면 없음).
- `documents.document.voided` — `document`, `type`, `number`. 문서가 `void` 로 쓰인 트랜잭션 안. aggregate `kit_documents.Document`, actor 는 무효로 만든 주체.
- `documents.document.reissued` — `document`, `type`, `number`, `sha256`(새 판), `revision`. 서명 전 문서가 새 판으로 다시 발행된 트랜잭션 안. aggregate `kit_documents.Document`, actor 는 재발행한 주체.
- `documents.sign.completed` — `request`(`SignRequest` pk), `document`, `number`, `document_sha256`, `completed_sha256`. 완료본이 만들어져 문서가 `signed` 로 쓰인 트랜잭션 안(한 번만). aggregate `kit_documents.SignRequest`, actor 없음(서명자는 계정이 없다). 이름·연락처·서명 이미지·내려받기 주소는 싣지 않는다.

## 메일함 사건 — `declare_event` 로 선언

처음부터 `emit` 이다. `payload` 는 id·이유 코드만 — 토큰·주소·공급자 오류 본문은 넣지 않는다(spec/modules/mailbox.md).

- `mailbox.connection.invalidated` — `connection`(`MailConnection` pk), `reason`(`invalid_grant`·`consent_required`·`AADSTS65001`·`scope_missing`·`forbidden`·`domain_policy`·`unauthorized`). 줄이 `needs_reconnect` 로 쓰인 트랜잭션 안(조건부 UPDATE 가 실제로 행을 바꾼 한 번만). 동기 Django 신호 `sandcorp_kit.mailbox.signals.connection_invalidated`(`connection`·`reason`)도 같은 자리에서 나간다. aggregate `kit_mailbox.MailConnection`.

## 개인정보 사건 — `declare_event` 로 선언

- `privacy.data.revealed` — 단건: `model`(`app.Model`), `fields`(필드 이름), `id`(내부 기본 키). 묶음(내보내기 원문 `reveal=1`): `model`, `fields`, `count`(`id` 없음). 접속기록·감사 행과 한 트랜잭션 안. 단건은 aggregate 가 대상 행, actor 는 열람한 주체. 원문·사유는 싣지 않는다. 이름은 `<모듈>.<대상>.<과거형>` 규칙 때문에 설계의 `privacy.revealed` 를 세 마디로 늘렸다.
- `privacy.data.purged` — `policy`(보관 정책 이름, 법정 보관 만료분은 `legal_hold.expired`), `model`(`app.Model`, 만료분은 `*`), `count`. 정책별 파기 한 배치의 DB 트랜잭션 안. 정보주체 식별자·값은 싣지 않는다(원장에만 내부 키가 있다).

## 사용량 신호 — 동기 Django 신호 (`emit` 아님)

`sandcorp_kit.usage.signals` 의 신호다. 같은 트랜잭션 안에서 보내고 outbox·저장소 사건 흐름을 타지 않는다(spec/modules/usage.md).

- `usage.limit.warned` — `tenant_id`, `rule`(규칙 key), `scope_key`, `window`, `window_key`. soft 규칙이 한도를 넘은 순간, 창마다 한 번(DB 길은 `UsageCounter.warned_at` 조건부 UPDATE 가 1행일 때, 캐시 길은 `KitCache.add` 가 참일 때). 받는 쪽 오류는 호출을 막지 않는다.
- `usage.limit.changed` — `tenant_id`, `rule`, `before`·`after`(`{limit, mode, enabled}`), `version`, `by`(쓴 주체 `sub`). `set_limit` 이 값을 바꾼 트랜잭션 안(값이 그대로면 보내지 않는다). 감사 행(`usage.limit.changed`)과 한 쌍이다.
- `usage.reservation.expired` — `tenant_id`, `reservation`(예약 id), `call_type`, `model`, `subject`, `amounts`(`{requests, tokens, cost_usd}`). `expire` 가 열린 채 시한이 지난 예약을 예약액으로 확정한 트랜잭션 안(예약 행을 먼저 닫은 뒤라 정산과 겹치지 않는다). 받는 쪽 오류는 그 예약의 확정을 롤백하고 다음 `expire` 가 다시 한다.
