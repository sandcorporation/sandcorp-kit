# 이벤트

이름은 `<모듈>.<대상>.<과거형>`.

| 이름 | 본문 |
|---|---|
| `perm.role.changed` | `tenant_id`, `change`(`created`·`updated`·`assigned`·`unassigned`), `role`(키), `membership_id`(배정·해제만, 그 밖 null). 동기 신호 — 바꾼 트랜잭션 안에서 보낸다(spec/modules/perm.md) |
