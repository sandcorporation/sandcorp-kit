"""`outbox.hasten` — 대기 행을 지금 다시 시도하게 당긴다(spec/modules/core.md 「당기기」)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, Tenant

TOPIC = "test.hasten"
OTHER = "test.hasten.other"
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
LATER = START + timedelta(hours=3)


class Sink:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send(self, row: Outbox) -> None:
        self.sent.append(row.idempotency_key)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return outbox.Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        pass


@pytest.fixture(autouse=True)
def sink() -> Sink:
    value = Sink()
    for_this_test(outbox.HANDLERS.override({TOPIC: value, OTHER: Sink()}))
    return value


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenants(db: None) -> tuple[Tenant, Tenant]:
    return Tenant.objects.create(slug="a", name="가"), Tenant.objects.create(slug="b", name="나")


def _put(tenant: Tenant | None, key: str, *, topic: str = TOPIC, **fields: Any) -> Outbox:
    row = outbox.enqueue(topic, {}, idempotency_key=key, due_at=LATER, tenant=tenant)
    if fields:
        Outbox.objects.filter(pk=row.pk).update(**fields)
    row.refresh_from_db()
    return row


def _due(row: Outbox) -> datetime:
    row.refresh_from_db()
    return row.due_at


def test_pending_rows_are_pulled_to_now_and_sent_next_run(
    tenants: tuple[Tenant, Tenant], sink: Sink, clock: FixedClock
) -> None:
    a, _ = tenants
    row = _put(a, "conn1:r1")
    assert worker.run_once("w").done == 0
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, key_prefix="conn1:") == 1
    assert _due(row) == START
    assert worker.run_once("w").done == 1
    assert sink.sent == ["conn1:r1"]


def test_ids_pull_only_those_rows(tenants: tuple[Tenant, Tenant], clock: FixedClock) -> None:
    a, _ = tenants
    one, two = _put(a, "k1"), _put(a, "k2")
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, ids=[one.pk, "no-such"]) == 1
        assert outbox.hasten(topic=TOPIC, ids=[]) == 0
    assert (_due(one), _due(two)) == (START, LATER)


def test_key_prefix_and_ids_must_both_match(
    tenants: tuple[Tenant, Tenant], clock: FixedClock
) -> None:
    a, _ = tenants
    row = _put(a, "c1:x")
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, key_prefix="c2:", ids=[row.pk]) == 0
        assert outbox.hasten(topic=TOPIC, key_prefix="c1:", ids=[row.pk]) == 1


def test_prefix_is_literal_not_pattern(tenants: tuple[Tenant, Tenant], clock: FixedClock) -> None:
    a, _ = tenants
    row = _put(a, "ab:1")
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, key_prefix="a%") == 0
        assert outbox.hasten(topic=TOPIC, key_prefix="a_") == 0
    assert _due(row) == LATER


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "sending", "locked_until": LATER},
        {"status": "dead"},
        {"status": "unknown"},
        {"status": "done", "finished_at": START},
        {"locked_until": LATER},  # 임대가 남은 대기 행(있어서는 안 되는 꼴) — 그래도 손대지 않는다
    ],
)
def test_other_states_and_leased_rows_stay(
    tenants: tuple[Tenant, Tenant], clock: FixedClock, fields: dict[str, Any]
) -> None:
    a, _ = tenants
    row = _put(a, "k", **fields)
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, key_prefix="k") == 0
    assert (_due(row), row.status) == (LATER, fields.get("status", "pending"))


def test_earlier_rows_are_not_delayed(tenants: tuple[Tenant, Tenant], clock: FixedClock) -> None:
    a, _ = tenants
    past = _put(a, "p", due_at=START - timedelta(hours=1))
    same = _put(a, "s", due_at=START)
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, ids=[past.pk, same.pk]) == 0
    assert (_due(past), _due(same)) == (START - timedelta(hours=1), START)


def test_only_due_at_changes(tenants: tuple[Tenant, Tenant], clock: FixedClock) -> None:
    a, _ = tenants
    row = _put(a, "k", attempts=3, max_attempts=12, last_error="끊김", lookup_first=True)
    before = {f.name: getattr(row, f.name) for f in Outbox._meta.concrete_fields}
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, key_prefix="k") == 1
    row.refresh_from_db()
    after = {f.name: getattr(row, f.name) for f in Outbox._meta.concrete_fields}
    assert {k for k in before if before[k] != after[k]} == {"due_at"}


def test_other_tenant_global_and_other_topic_rows_stay(
    tenants: tuple[Tenant, Tenant], clock: FixedClock
) -> None:
    a, b = tenants
    mine, theirs = _put(a, "k1"), _put(b, "k2")
    glob = _put(None, "k3")
    other_topic = _put(a, "k4", topic=OTHER)
    with with_tenant(a):
        assert outbox.hasten(topic=TOPIC, key_prefix="k") == 1
    assert (_due(mine), _due(theirs), _due(glob), _due(other_topic)) == (START, LATER, LATER, LATER)
    assert outbox.hasten(topic=TOPIC, key_prefix="k") == 1  # 문맥 없음 — 전역 행만
    assert _due(glob) == START
    assert outbox.hasten(topic=TOPIC, key_prefix="k", tenant=b) == 1
    assert _due(theirs) == START


@pytest.mark.parametrize(
    "kwargs",
    [{"topic": TOPIC}, {"topic": TOPIC, "key_prefix": ""}, {"topic": "", "key_prefix": "k"}],
)
def test_empty_condition_is_refused_and_nothing_changes(
    tenants: tuple[Tenant, Tenant], clock: FixedClock, kwargs: dict[str, str]
) -> None:
    a, _ = tenants
    row = _put(a, "k")
    with with_tenant(a), pytest.raises(InvalidArgs):
        outbox.hasten(**kwargs)
    assert _due(row) == LATER


def test_one_conditional_update_no_read_first(
    tenants: tuple[Tenant, Tenant], clock: FixedClock
) -> None:
    a, _ = tenants
    _put(a, "k")
    with with_tenant(a), CaptureQueriesContext(connection) as queries:
        outbox.hasten(topic=TOPIC, key_prefix="k")
    sql = [q["sql"] for q in queries]
    assert len(sql) == 1 and sql[0].startswith("UPDATE")
