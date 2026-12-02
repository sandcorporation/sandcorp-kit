"""임대 다시 잡기 조건·넘겨받기(`core.lease`) — `held` 의 여집합이라 어느 순간에도 주인은 하나."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.db.models import Q

from sandcorp_kit.core import lease
from sandcorp_kit.core.models import Outbox

pytestmark = pytest.mark.django_db

AT = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
SENDING = Outbox.Status.SENDING


def _row(locked_until: datetime) -> Outbox:
    row = Outbox.objects.create(
        topic="test.lease",
        payload={},
        idempotency_key="k",
        due_at=AT,
        status=SENDING,
        attempts=1,
        locked_until=locked_until,
        created_at=AT,
    )
    return row


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_expired_is_the_complement_of_held(offset: int) -> None:
    """마감 정각은 아직 주인 몫 — 한 순간에 주인과 다시 잡을 수 있는 쪽이 동시에 있지 않다."""
    row = _row(AT + timedelta(seconds=offset))
    mine = Outbox.objects.filter(Q(pk=row.pk) & lease.held(Q(status=SENDING), AT)).count()
    free = Outbox.objects.filter(Q(pk=row.pk) & lease.expired(SENDING, AT)).count()
    assert (mine, free) == ((1, 0) if offset >= 0 else (0, 1))


def test_take_over_only_after_the_lease_ends() -> None:
    row = _row(AT)
    until = AT + timedelta(minutes=5)
    assert lease.take_over(Outbox.objects, row.pk, SENDING, at=AT, until=until) == 0
    later = AT + timedelta(seconds=1)
    assert lease.take_over(Outbox.objects, row.pk, SENDING, at=later, until=until) == 1
    row.refresh_from_db()
    assert (row.attempts, row.locked_until) == (2, until)
    # 새 주인의 마감이 살아 있는 동안은 또 잡히지 않는다
    assert lease.take_over(Outbox.objects, row.pk, SENDING, at=later, until=until) == 0


def test_strict_held_gives_the_boundary_to_the_other_claimer() -> None:
    """`strict`(ImportJob 확정) — 마감 정각은 주인이 아니다(다시 잡기가 `<=`)."""
    row = _row(AT)
    plain = Outbox.objects.filter(Q(pk=row.pk) & lease.held(Q(status=SENDING), AT)).count()
    strict = Outbox.objects.filter(
        Q(pk=row.pk) & lease.held(Q(status=SENDING), AT, strict=True)
    ).count()
    assert (plain, strict) == (1, 0)


def test_turns_yield_the_rest_of_the_batch() -> None:
    assert [(item, list(rest)) for item, rest in lease.turns(["a", "b", "c"])] == [
        ("a", ["b", "c"]),
        ("b", ["c"]),
        ("c", []),
    ]
