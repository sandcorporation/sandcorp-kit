"""`kit_ai.0008_drop_krw` 를 실제로 거는 시험 — 칸·표를 지우고 다시 만들고, 직전 검사로 멈춘다.

DDL 이라 시험마다 옛 모양을 만들고 끝점으로 되돌린다(`transaction=True`).
나머지 자료 시험은 `test_usage_migration.py`."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from sandcorp_kit.core.models import Tenant
from tests.usage_migration_helpers import (
    DROP,
    FROM_AI,
    RATIO,
    RULE,
    D,
    _apply,
    _columns,
    _forward,
    _models,
    _run,
    _seed,
    _tables,
    _unapply,
    _wipe,
    ratio_setting,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def old_shape() -> Iterator[Any]:  # Any: 이력 모델 apps
    """옛 원화 모양(0006 상태·0007·0008 안 돌림)의 이력 모델 apps. 끝나면 끝점으로 되돌린다."""
    _unapply(DROP, FROM_AI)
    apps = MigrationExecutor(connection).loader.project_state(FROM_AI, at_end=False).apps
    try:
        yield apps
    finally:
        _wipe()
        _apply(FROM_AI, DROP)


@pytest.fixture
def tenants() -> tuple[Tenant, Tenant]:
    return (
        Tenant.objects.create(slug="alpha", name="앱 A"),
        Tenant.objects.create(slug="beta", name="앱 B"),
    )


def test_drop_removes_the_old_columns_and_table_after_a_clean_copy(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(RATIO):
        _apply(FROM_AI, DROP)
    columns = _columns("kit_ai_airun")
    assert "cost_krw" not in columns and "reserved_krw" not in columns
    assert {"cost_usd", "usage_reservation_id"} <= columns
    assert "kit_ai_aibudget" not in _tables()
    assert m.run.objects.count() == 5 and m.counter.objects.count() == 3


ODD_RATIO = Decimal("1399.99")  # 나누어 떨어지지 않는 비율 — 왕복의 올림이 드러난다
FLOOR_EDGE_RATIO = Decimal(
    "100.000001"
)  # 하한(100) 바로 위 — KRW 한 단계가 1 마이크로달러에 가깝다


@pytest.mark.parametrize("ratio", [ODD_RATIO, FLOOR_EDGE_RATIO])
def test_a_real_round_trip_rounds_up_by_at_most_one_micro_dollar_per_row(
    old_shape: Any, tenants: tuple[Tenant, Tenant], ratio: Decimal
) -> None:
    """실제 그래프로 왕복한다 — 앞(0007) → 칸 삭제(0008) → 칸 재생성(0008 되돌림) → 되돌림(0007) →
    다시 앞. 되돌림은 비상 길이고 정본 복구는 덤프이므로 계약은 「왕복마다 행당 최대 1 마이크로달러
    올림」이다."""
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(ratio):
        _apply(FROM_AI, DROP)
        first_usd = dict(m.run.objects.values_list("pk", "cost_usd"))
        first_used = {
            (c.tenant_id, c.window_key): c.used for c in m.counter.objects.filter(rule_key=RULE)
        }
        _unapply(DROP)  # 0008 되돌림이 칸을 0 으로 다시 만든다 — 원래 cost_krw 는 남지 않는다
        assert not m.run.objects.exclude(cost_krw=0).exists()
        _unapply(FROM_AI)  # 0007 되돌림이 USD 에서 원화를 다시 낸다(올림)
        _apply(FROM_AI)
    micro = D("0.000001")
    again_usd = dict(m.run.objects.values_list("pk", "cost_usd"))
    assert again_usd.keys() == first_usd.keys()
    for pk, first in first_usd.items():
        assert first <= again_usd[pk] <= first + micro
    again_used = {
        (c.tenant_id, c.window_key): c.used for c in m.counter.objects.filter(rule_key=RULE)
    }
    assert again_used.keys() == first_used.keys()
    for key, first_value in first_used.items():
        assert first_value <= again_used[key] <= first_value + 1
    # 올림이 실제로 일어난다(이 비율에서 한 칸 이상) — 열을 건너뛰면 보이지 않는 값이다
    assert again_usd != first_usd or again_used != first_used


# ⓕ 0008 직전 검사 ─────────────────────────────────────────────────────────


def test_empty_cost_usd_stops_and_leaves_the_tables(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(RATIO):
        _forward(old_shape)
    m.run.objects.filter(cost_krw=D("1000")).update(cost_usd=0)
    with pytest.raises(RuntimeError, match=r"cost_usd 가 비어 있는 AiRun 1행"):
        _apply(DROP)
    assert {"cost_krw", "reserved_krw"} <= _columns("kit_ai_airun")
    assert "kit_ai_aibudget" in _tables()
    assert {s.status for s in m.state.objects.all()} == {"done"}  # 비어 있음은 aborted 가 아니다


def test_budget_without_a_counter_stops_and_leaves_the_tables(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(RATIO):
        _forward(old_shape)
    m.counter.objects.filter(tenant_id=tenants[1].pk).delete()
    with pytest.raises(RuntimeError, match=r"AiBudget 1행"):
        _apply(DROP)
    assert "kit_ai_aibudget" in _tables()


def _write_cost(m: SimpleNamespace, a: Tenant) -> None:
    m.run.objects.filter(cost_krw=D("1000")).update(cost_krw=D("1001"))


def _pending_run(m: SimpleNamespace, a: Tenant) -> None:
    _run(m, a, "0", status="pending", settled_at=None)


def _reserve_budget(m: SimpleNamespace, a: Tenant) -> None:
    m.budget.objects.filter(tenant_id=a.pk, month="2026-03").update(reserved=D("5"))


def _spend_budget(m: SimpleNamespace, a: Tenant) -> None:
    m.budget.objects.filter(tenant_id=a.pk, month="2026-03").update(spent=D("1351.5"))


def _new_run(m: SimpleNamespace, a: Tenant) -> None:
    _run(m, a, "0", status="refused")


@pytest.mark.parametrize(
    "trace", [_write_cost, _pending_run, _reserve_budget, _spend_budget, _new_run]
)
def test_old_write_trace_aborts_the_migration_and_it_stays_stopped(
    old_shape: Any, tenants: tuple[Tenant, Tenant], trace: Any
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _forward(old_shape)
    usd = sorted(m.run.objects.values_list("pk", "cost_usd"))
    counters = sorted(m.counter.objects.values_list("tenant_id", "window_key", "used"))
    trace(m, a)  # 옛 writer 가 ④ 와 ⑤ 사이에 쓴 흔적
    with pytest.raises(RuntimeError, match=r"옛 쓰기 흔적"):
        _apply(DROP)
    states = list(m.state.objects.order_by("tenant_id"))
    assert {s.status for s in states} == {"aborted"}
    assert "옛 쓰기 흔적" in states[0].reason
    assert {"cost_krw", "reserved_krw"} <= _columns("kit_ai_airun")  # 아무것도 안 지웠다
    assert "kit_ai_aibudget" in _tables()
    assert sorted(m.run.objects.filter(cost_krw__gt=0).values_list("pk", "cost_usd")) == [
        item for item in usd if item[1] > 0
    ]
    assert sorted(m.counter.objects.values_list("tenant_id", "window_key", "used")) == counters
    # 다시 migrate 해도 같은 오류로 멈춘다 — 지문을 다시 잡지 않는다(흔적을 지워도 aborted)
    stamped = sorted(m.state.objects.values_list("pk", "fingerprint", "updated_at"))
    with pytest.raises(RuntimeError, match=r"aborted"):
        _apply(DROP)
    assert sorted(m.state.objects.values_list("pk", "fingerprint", "updated_at")) == stamped
