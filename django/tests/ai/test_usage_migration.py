"""ai 원화 데이터의 USD 이전 — `kit_ai.0007_usage_from_ai`(앞·되돌림)의 자료 시험.

design.md M5 「M17 합침」 시험 ⓐ–ⓖ. 옛 원화 모양(0006 상태)에 행을 심고 이전 함수를 부른다.
0008 이 칸·표를 지우고 다시 만드는 시험은 `test_usage_migration_ddl.py`.

옛 모양은 모듈에서 한 번만 만들고 시험은 롤백으로 끝낸다(시험마다 칸을 지우고 다시 만들면 DDL 에
전체 flush 까지 시험당 0.3초가 든다)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import from_ai
from tests.usage_migration_helpers import (
    DROP,
    FROM_AI,
    LINK,
    RATIO,
    RULE,
    D,
    _apply,
    _assert_close,
    _backward,
    _forward,
    _micro,
    _models,
    _reset_old_shape,
    _run,
    _seed,
    _unapply,
    _untouched,
    ratio_setting,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def _old_shape_schema(django_db_setup: None, django_db_blocker: Any) -> Iterator[Any]:
    """옛 원화 모양(0006 상태·0007·0008 안 돌림)의 이력 모델 apps. 끝나면 끝점으로 되돌린다."""
    with django_db_blocker.unblock():
        _unapply(DROP, FROM_AI)
        apps = MigrationExecutor(connection).loader.project_state(FROM_AI, at_end=False).apps
    try:
        yield apps
    finally:
        with django_db_blocker.unblock():
            _reset_old_shape()
            _apply(FROM_AI, DROP)


@pytest.fixture
def old_shape(_old_shape_schema: Any) -> Any:  # Any: 이력 모델 apps
    return _old_shape_schema


@pytest.fixture
def tenants() -> tuple[Tenant, Tenant]:
    return (
        Tenant.objects.create(slug="alpha", name="앱 A"),
        Tenant.objects.create(slug="beta", name="앱 B"),
    )


# ⓐ 이전 ────────────────────────────────────────────────────────────────────


def test_forward_converts_runs_and_budgets_at_the_stored_ratio(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _forward(old_shape)
    assert sorted(m.run.objects.filter(tenant_id=a.pk).values_list("cost_usd", flat=True)) == [
        D("0"),
        D("0.250358"),
        D("0.500000"),
        D("0.714286"),
    ]
    assert m.run.objects.get(tenant_id=b.pk).cost_usd == D("1.500286")
    counters = {(c.tenant_id, c.window_key): c for c in m.counter.objects.filter(rule_key=RULE)}
    assert {key: c.used for key, c in counters.items()} == {
        (a.pk, "2026-03"): _micro("1350.5"),
        (a.pk, "2026-02"): _micro("700"),
        (b.pk, "2026-03"): _micro("2100.4"),
    }
    first = counters[(a.pk, "2026-03")]
    assert (first.reserved, first.scope_key, first.warned_at) == (0, "-", None)
    assert first.window_end == datetime(2026, 3, 31, 15, tzinfo=UTC)  # 서울 4월 1일 0시
    states = {s.tenant_id: s for s in m.state.objects.all()}
    assert {s.status for s in states.values()} == {"done"}
    assert {s.ratio for s in states.values()} == {RATIO}
    assert states[a.pk].fingerprint["run_nonzero"] == 3  # 지문이 시작 값을 담는다
    assert states[a.pk].fingerprint["budget_spent"] == "2050.5000"
    # 같은 달 합이 USD 로 맞는다 — 실행 합은 행마다 올림이라 행 수 × 10⁻⁶ 안
    month_total = sum(c.used for c in counters.values() if c.window_key == "2026-03")
    runs_total = sum(r.cost_usd for r in m.run.objects.filter(month="2026-03"))
    assert abs(D(month_total) / 1_000_000 - runs_total) <= D("0.000004")


def test_rerun_after_done_changes_nothing(old_shape: Any, tenants: tuple[Tenant, Tenant]) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _forward(old_shape)
        before = sorted(m.counter.objects.values_list("tenant_id", "window_key", "used"))
        from_ai.forward(old_shape, SimpleNamespace(connection=connection))
    assert sorted(m.counter.objects.values_list("tenant_id", "window_key", "used")) == before
    assert m.state.objects.count() == 2


# ⓑ 비율 ────────────────────────────────────────────────────────────────────


def test_rows_without_a_ratio_stop_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(), pytest.raises(RuntimeError, match=r"MIGRATE_KRW_PER_USD"):
        _forward(old_shape)
    assert _untouched(m)


def test_no_rows_pass_without_a_ratio(old_shape: Any) -> None:
    m = _models(old_shape)
    with ratio_setting():
        _forward(old_shape)
    assert _untouched(m)


@pytest.mark.parametrize("bad", [0, -5, "abc", "1400.1234567", float("nan"), True])
def test_invalid_ratio_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant], bad: object
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(bad), pytest.raises(RuntimeError, match=r"MIGRATE_KRW_PER_USD"):
        _forward(old_shape)
    assert _untouched(m)


@pytest.mark.parametrize("low", ["1.3", "99.999999"])
def test_a_ratio_below_the_floor_is_a_config_error_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant], low: object
) -> None:
    """KRW 4자리 한 단계(0.0001)가 1 마이크로달러를 넘는 환율(< 100)은 왕복 계약(행당 최대 1
    마이크로달러 올림)을 깬다 — 이전을 시작하기 전에 막는다."""
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(low), pytest.raises(KitConfigError, match=r"MIGRATE_KRW_PER_USD.*100"):
        _forward(old_shape)
    assert _untouched(m)


def test_the_floor_ratio_itself_is_accepted(old_shape: Any, tenants: tuple[Tenant, Tenant]) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(100):
        _forward(old_shape)
    assert m.state.objects.first().ratio == D("100")


def test_explicit_legacy_ai_ratio_is_the_fallback(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(ai_value=1400):  # `USAGE["MIGRATE_KRW_PER_USD"]` 가 없을 때만
        _forward(old_shape)
    assert m.state.objects.first().ratio == RATIO


# ⓒ 옛 pending · 기존 카운터 ─────────────────────────────────────────────────


def test_old_pending_run_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    _run(m, tenants[0], "0", status="pending", settled_at=None, reserved_krw=D("350"))
    with ratio_setting(RATIO), pytest.raises(RuntimeError, match=r"pending"):
        _forward(old_shape)
    assert _untouched(m)


def test_budget_with_reserved_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    m.budget.objects.filter(tenant_id=tenants[0].pk, month="2026-03").update(reserved=D("5"))
    with ratio_setting(RATIO), pytest.raises(RuntimeError, match=r"pending"):
        _forward(old_shape)
    assert _untouched(m)


def test_existing_target_counter_without_state_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    m.counter.objects.create(
        tenant_id=tenants[1].pk, rule_key=RULE, scope_key="-", window_key="2026-03", used=7
    )
    with ratio_setting(RATIO), pytest.raises(RuntimeError, match=r"이미 있다"):
        _forward(old_shape)
    assert m.state.objects.count() == 0
    assert not m.run.objects.exclude(cost_usd=0).exists()
    assert m.counter.objects.get().used == 7


# ⓓ 저장된 비율 ─────────────────────────────────────────────────────────────


def _copying_state(m: SimpleNamespace, tenant: Tenant, ratio: Decimal = RATIO) -> None:
    m.state.objects.create(
        tenant_id=tenant.pk,
        name="from_ai",
        status="copying",
        ratio=ratio,
        fingerprint={},
        updated_at=datetime(2026, 3, 5, tzinfo=UTC),
    )


def test_resume_uses_the_stored_ratio_and_stops_when_the_setting_differs(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    _copying_state(m, a)
    _copying_state(m, b)
    with ratio_setting(1500), pytest.raises(RuntimeError, match=r"저장된 1400"):
        _forward(old_shape)
    assert not m.counter.objects.exists()
    assert not m.run.objects.exclude(cost_usd=0).exists()
    with ratio_setting():  # 설정을 지웠다 — 저장된 값
        _forward(old_shape)
    assert m.run.objects.get(tenant_id=b.pk).cost_usd == D("1.500286")
    assert {s.status for s in m.state.objects.all()} == {"done"}


def test_backward_uses_the_stored_ratio_and_stops_when_the_setting_differs(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _forward(old_shape)
    with ratio_setting(1500), pytest.raises(RuntimeError, match=r"저장된 1400"):
        _backward(old_shape)
    assert m.counter.objects.filter(rule_key=RULE).count() == 3  # 아무것도 안 바뀌었다
    m.budget.objects.all().delete()  # 0008 을 돌린 뒤의 모양
    with ratio_setting():
        _backward(old_shape)
    assert m.counter.objects.count() == 0
    _assert_close(m.budget.objects.get(tenant_id=b.pk, month="2026-03").spent, D("2100.4"))


# ⓔ 이어 돌리기 ─────────────────────────────────────────────────────────────


def test_resume_fills_only_the_rest_and_keeps_what_is_there(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    _copying_state(m, a)
    _copying_state(m, b)
    kept = m.run.objects.get(tenant_id=b.pk)
    m.run.objects.filter(pk=kept.pk).update(cost_usd=D("0.5"))  # 앞 시도가 채운 값(비율 밖)
    m.counter.objects.create(
        tenant_id=a.pk, rule_key=RULE, scope_key="-", window_key="2026-02", used=999
    )
    with ratio_setting(RATIO):
        _forward(old_shape)
    assert m.run.objects.get(pk=kept.pk).cost_usd == D("0.5")  # 덮지 않았다
    assert m.run.objects.get(tenant_id=a.pk, cost_krw=D("1000")).cost_usd == D("0.714286")
    assert m.counter.objects.get(tenant_id=a.pk, window_key="2026-02").used == 999
    assert m.counter.objects.get(tenant_id=a.pk, window_key="2026-03").used == _micro("1350.5")
    assert {s.status for s in m.state.objects.all()} == {"done"}


def test_aborted_state_stops_the_forward_run(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    _copying_state(m, tenants[0])
    m.state.objects.update(status="aborted", reason="쓰기 흔적")
    with ratio_setting(RATIO), pytest.raises(RuntimeError, match=r"aborted"):
        _forward(old_shape)
    assert m.counter.objects.count() == 0


# ⓖ 되돌림 · 다시 앞으로 · kit_ai 없는 설치 ─────────────────────────────────


def test_backward_restores_krw_within_the_tolerance_and_removes_only_what_moved(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    originals = {r.pk: r.cost_krw for r in m.run.objects.all()}
    with ratio_setting(RATIO):
        _forward(old_shape)
    other = m.counter.objects.create(
        tenant_id=a.pk, rule_key="edge.tenant.day", scope_key="-", window_key="2026-03-05", used=3
    )
    moved = m.reservation.objects.create(  # 정산 끝난 ai 예약 — 옮긴 것
        tenant_id=a.pk,
        status="settled",
        call_type="ai.report",
        model="main",
        amounts={},
        bucket_date=datetime(2026, 3, 5, tzinfo=UTC).date(),
        holds=[],
        created_at=datetime(2026, 3, 5, tzinfo=UTC),
        expires_at=datetime(2026, 3, 5, tzinfo=UTC),
    )
    keep = m.reservation.objects.create(  # 다른 호출 종류의 예약 — 남는다
        tenant_id=a.pk,
        status="settled",
        call_type="chat",
        model="main",
        amounts={},
        bucket_date=datetime(2026, 3, 5, tzinfo=UTC).date(),
        holds=[],
        created_at=datetime(2026, 3, 5, tzinfo=UTC),
        expires_at=datetime(2026, 3, 5, tzinfo=UTC),
    )
    m.run.objects.filter(cost_krw=D("1000")).update(usage_reservation_id=moved.pk)
    m.budget.objects.all().delete()  # 0008 을 돌린 뒤의 모양 — 되돌림이 칸·표를 다시 만든 상태
    with ratio_setting(RATIO):
        _backward(old_shape)
    for run in m.run.objects.all():
        _assert_close(run.cost_krw, originals[run.pk])
        assert run.usage_reservation_id is None
    for budget in m.budget.objects.all():
        assert budget.reserved == 0
    _assert_close(m.budget.objects.get(tenant_id=a.pk, month="2026-03").spent, D("1350.5"))
    _assert_close(m.budget.objects.get(tenant_id=b.pk, month="2026-03").spent, D("2100.4"))
    assert list(m.counter.objects.values_list("pk", flat=True)) == [other.pk]  # 다른 규칙은 남음
    assert list(m.reservation.objects.values_list("pk", flat=True)) == [keep.pk]
    assert m.state.objects.count() == 0


def test_backward_stops_while_an_ai_reservation_is_open(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _forward(old_shape)
    m.reservation.objects.create(
        tenant_id=a.pk,
        status="open",
        call_type="ai.report",
        model="main",
        amounts={},
        bucket_date=datetime(2026, 3, 5, tzinfo=UTC).date(),
        holds=[],
        created_at=datetime(2026, 3, 5, tzinfo=UTC),
        expires_at=datetime(2026, 3, 5, tzinfo=UTC),
    )
    with pytest.raises(RuntimeError, match=r"열린 ai 예약 1건"):
        _backward(old_shape)
    assert m.counter.objects.filter(rule_key=RULE).count() == 3
    assert m.state.objects.count() == 2
    assert m.budget.objects.count() == 3  # 0008 을 안 돌렸으니 옛 표 그대로


def test_backward_stops_when_the_budget_month_already_exists(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _forward(old_shape)
    with pytest.raises(RuntimeError, match=r"AiBudget 행 3개가 이미 있다"):
        _backward(old_shape)  # 0008 을 안 돌려 옛 표가 남아 있다 — 덮지 않고 멈춘다
    assert m.counter.objects.filter(rule_key=RULE).count() == 3


def test_kit_usage_migrations_do_not_depend_on_kit_ai() -> None:
    """`kit_usage` 만 깐 DB 에 나중에 `kit_ai` 를 더해도 이력이 어긋나지 않으려면 `kit_usage` 의
    의존이 `INSTALLED_APPS` 에 따라 바뀌면 안 된다 — 이전은 `kit_ai` 쪽 마이그레이션이다."""
    loader = MigrationExecutor(connection).loader
    usage = {key: mig for key, mig in loader.disk_migrations.items() if key[0] == "kit_usage"}
    assert usage and ("kit_usage", "0002_from_ai") not in usage
    for mig in usage.values():
        assert all(app != "kit_ai" for app, _ in mig.dependencies)
    ai = loader.disk_migrations[FROM_AI]
    assert set(ai.dependencies) == {LINK, ("kit_usage", "0001_initial")}
    loader.check_consistent_history(connection)


def test_backward_without_a_state_row_needs_the_setting(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _ = tenants
    m = _models(old_shape)
    m.counter.objects.create(
        tenant_id=a.pk, rule_key=RULE, scope_key="-", window_key="2026-03", used=1_500_000
    )
    _run(m, a, "0", cost_usd=D("1.5"))
    with ratio_setting(), pytest.raises(RuntimeError, match=r"MIGRATE_KRW_PER_USD"):
        from_ai.backward(old_shape, SimpleNamespace(connection=connection))
    assert m.counter.objects.count() == 1
    with ratio_setting(RATIO):
        from_ai.backward(old_shape, SimpleNamespace(connection=connection))
    assert m.budget.objects.get().spent == D("2100.0000")  # 1.5 × 1400 — 정확히 나뉜다
    assert m.run.objects.get().cost_krw == D("2100.0000")
    assert m.counter.objects.count() == 0


def test_installs_without_kit_ai_do_nothing(tenants: tuple[Tenant, Tenant]) -> None:
    """`kit_usage` 만 있는 상태(조상에 `kit_ai` 없음)에서는 앞·되돌림이 아무 일도 하지 않는다."""
    apps = MigrationExecutor(connection).loader.project_state(("kit_usage", "0001_initial")).apps
    with pytest.raises(LookupError):
        apps.get_model("kit_ai", "AiRun")
    counter = apps.get_model("kit_usage", "UsageCounter")
    counter.objects.create(
        tenant_id=tenants[0].pk, rule_key=RULE, scope_key="-", window_key="2026-03", used=5
    )
    editor = SimpleNamespace(connection=connection)
    with ratio_setting():
        from_ai.forward(apps, editor)
        from_ai.backward(apps, editor)
    assert counter.objects.get().used == 5  # 되돌림도 카운터를 지우지 않는다
