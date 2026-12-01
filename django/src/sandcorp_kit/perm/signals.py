"""이벤트 `perm.role.changed`(spec/events.md) — 동기 신호, 바꾼 트랜잭션 안에서 보낸다.

인자: `tenant_id`, `change`(`created`·`updated`·`assigned`·`unassigned`), `role`(키),
`membership_id`(배정·해제만, 그 밖은 None).
"""

from django.dispatch import Signal

role_changed = Signal()
