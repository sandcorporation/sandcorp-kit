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
