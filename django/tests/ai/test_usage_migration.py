"""ai 원화 데이터의 USD 이전 — `kit_ai.0007_usage_from_ai`(앞·되돌림)와
`kit_ai.0008_drop_krw`(design.md M5 「M17 합침」 시험 ⓐ–ⓖ). 실제 DB 에서 `MigrationExecutor` 로
옛 원화 모양(0006 상태)에 행을 심고 앞뒤로 돈다.
마이그레이션마다 그것의 조상만으로 만든 상태에서 돌려 CPU 를 아낀다
(전체 상태를 그리면 1초를 넘는다)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import from_ai

pytestmark = pytest.mark.django_db(transaction=True)

LINK = ("kit_ai", "0006_usage_link")
FROM_AI = ("kit_ai", "0007_usage_from_ai")
DROP = ("kit_ai", "0008_drop_krw")
RULE = "ai.monthly.cost"
RATIO = Decimal("1400")
D = Decimal


def _unapply(*keys: tuple[str, str]) -> None:
    executor = MigrationExecutor(connection)
    for key in keys:
        if key in executor.loader.applied_migrations:
            before = executor.loader.project_state(key, at_end=False)
            executor.unapply_migration(before, executor.loader.graph.nodes[key])


def _apply(*keys: tuple[str, str]) -> None:
    executor = MigrationExecutor(connection)
    for key in keys:
        if key not in executor.loader.applied_migrations:
            before = executor.loader.project_state(key, at_end=False)
            executor.apply_migration(before, executor.loader.graph.nodes[key])


def _wipe() -> None:
    """심은 행을 지운다(되돌림이 칸을 다시 만들 때 NOT NULL 이 막지 않게 — 자식 먼저)."""
    with connection.cursor() as cursor:
        tables = set(connection.introspection.table_names(cursor))
        for table in (
            "kit_ai_airun",
            "kit_ai_aibudget",
            "kit_usage_usagecounter",
            "kit_usage_usagereservation",
            "kit_usage_usagemigration",
        ):
            if table in tables:
                cursor.execute(f"DELETE FROM {table}")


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


@contextmanager
def ratio_setting(value: object = None, *, ai_value: object = None) -> Iterator[None]:
    kit: dict[str, Any] = settings.SANDCORP_KIT  # Any: 설정
    usage = dict(kit.get("USAGE", {}))
    ai = {k: v for k, v in kit.get("AI", {}).items() if k != "KRW_PER_USD"}
    if value is not None:
        usage["MIGRATE_KRW_PER_USD"] = value
    else:
        usage.pop("MIGRATE_KRW_PER_USD", None)
    if ai_value is not None:
        ai["KRW_PER_USD"] = ai_value
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "USAGE": usage, "AI": ai}):
        yield


def _models(apps: Any) -> SimpleNamespace:  # Any: 이력 모델 apps
    return SimpleNamespace(
        run=apps.get_model("kit_ai", "AiRun"),
        budget=apps.get_model("kit_ai", "AiBudget"),
        counter=apps.get_model("kit_usage", "UsageCounter"),
        reservation=apps.get_model("kit_usage", "UsageReservation"),
        state=apps.get_model("kit_usage", "UsageMigration"),
    )


def _run(m: SimpleNamespace, tenant: Tenant, krw: str, **extra: Any) -> Any:  # Any: 이력 행
    values: dict[str, Any] = {  # Any: 이력 모델 값
        "tenant_id": tenant.pk,
        "purpose": "report",
        "provider": "fake",
        "model": "main",
        "input_digest": "d",
        "month": "2026-03",
        "status": "ok",
        "principal": "u1",
        "principal_kind": "user",
        "cost_krw": D(krw),
        "settled_at": datetime(2026, 3, 5, tzinfo=UTC),
    }
    values.update(extra)
    return m.run.objects.create(**values)


def _seed(m: SimpleNamespace, a: Tenant, b: Tenant) -> None:
    """정산 끝난 실행·한도 거부 실행·두 달 예산 — 비율 1400 으로 나누면 소수가 길다."""
    _run(m, a, "1000")
    _run(m, a, "350.5", status="error")
    _run(m, a, "0", status="budget_exceeded", error_code="usage_limit:ai.monthly.cost")
    _run(m, a, "700", month="2026-02")
    _run(m, b, "2100.4")
    m.budget.objects.create(tenant_id=a.pk, month="2026-03", spent=D("1350.5"), reserved=0)
    m.budget.objects.create(tenant_id=a.pk, month="2026-02", spent=D("700"), reserved=0)
    m.budget.objects.create(tenant_id=b.pk, month="2026-03", spent=D("2100.4"), reserved=0)


def _micro(krw: str) -> int:
    return int(from_ai._ceil(D(krw) / RATIO, from_ai.USD_QUANT) * 1_000_000)


def _untouched(m: SimpleNamespace) -> bool:
    """쓰기 0 — 상태 행·카운터가 없고 `cost_usd` 가 그대로(0)."""
    return (
        m.state.objects.count() == 0
        and m.counter.objects.count() == 0
        and not m.run.objects.exclude(cost_usd=0).exists()
    )


def _assert_close(restored: Decimal, original: Decimal) -> None:
    """왕복(KRW → USD → KRW)은 큰 쪽으로만 비율 × 10⁻⁶ + 10⁻⁴ 원 이내로 틀린다(design.md)."""
    assert original <= restored <= original + RATIO * D("0.000001") + D("0.0001")


def _columns(table: str) -> set[str]:
    with connection.cursor() as cursor:
        return {c.name for c in connection.introspection.get_table_description(cursor, table)}


def _tables() -> set[str]:
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor))


# ⓐ 이전 ────────────────────────────────────────────────────────────────────


def test_forward_converts_runs_and_budgets_at_the_stored_ratio(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _apply(FROM_AI)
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
        _apply(FROM_AI)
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
        _apply(FROM_AI)
    assert _untouched(m)


def test_no_rows_pass_without_a_ratio(old_shape: Any) -> None:
    m = _models(old_shape)
    with ratio_setting():
        _apply(FROM_AI)
    assert _untouched(m)


@pytest.mark.parametrize("bad", [0, -5, "abc", "1400.1234567", float("nan"), True])
def test_invalid_ratio_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant], bad: object
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(bad), pytest.raises(RuntimeError, match=r"MIGRATE_KRW_PER_USD"):
        _apply(FROM_AI)
    assert _untouched(m)


def test_explicit_legacy_ai_ratio_is_the_fallback(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(ai_value=1400):  # `USAGE["MIGRATE_KRW_PER_USD"]` 가 없을 때만
        _apply(FROM_AI)
    assert m.state.objects.first().ratio == RATIO


# ⓒ 옛 pending · 기존 카운터 ─────────────────────────────────────────────────


def test_old_pending_run_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    _run(m, tenants[0], "0", status="pending", settled_at=None, reserved_krw=D("350"))
    with ratio_setting(RATIO), pytest.raises(RuntimeError, match=r"pending"):
        _apply(FROM_AI)
    assert _untouched(m)


def test_budget_with_reserved_stops_before_any_write(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    m.budget.objects.filter(tenant_id=tenants[0].pk, month="2026-03").update(reserved=D("5"))
    with ratio_setting(RATIO), pytest.raises(RuntimeError, match=r"pending"):
        _apply(FROM_AI)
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
        _apply(FROM_AI)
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
        _apply(FROM_AI)
    assert not m.counter.objects.exists()
    assert not m.run.objects.exclude(cost_usd=0).exists()
    with ratio_setting():  # 설정을 지웠다 — 저장된 값
        _apply(FROM_AI)
    assert m.run.objects.get(tenant_id=b.pk).cost_usd == D("1.500286")
    assert {s.status for s in m.state.objects.all()} == {"done"}


def test_backward_uses_the_stored_ratio_and_stops_when_the_setting_differs(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(RATIO):
        _apply(FROM_AI)
    with ratio_setting(1500), pytest.raises(RuntimeError, match=r"저장된 1400"):
        _unapply(FROM_AI)
    assert m.counter.objects.filter(rule_key=RULE).count() == 3  # 아무것도 안 바뀌었다
    m.budget.objects.all().delete()  # 0008 을 돌린 뒤의 모양
    with ratio_setting():
        _unapply(FROM_AI)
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
        _apply(FROM_AI)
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
        _apply(FROM_AI)
    assert m.counter.objects.count() == 0


# ⓕ 0008 직전 검사 ─────────────────────────────────────────────────────────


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


def test_empty_cost_usd_stops_and_leaves_the_tables(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    m = _models(old_shape)
    _seed(m, *tenants)
    with ratio_setting(RATIO):
        _apply(FROM_AI)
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
        _apply(FROM_AI)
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
        _apply(FROM_AI)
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


# ⓖ 되돌림 · 다시 앞으로 · kit_ai 없는 설치 ─────────────────────────────────


def test_backward_restores_krw_within_the_tolerance_and_removes_only_what_moved(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    originals = {r.pk: r.cost_krw for r in m.run.objects.all()}
    with ratio_setting(RATIO):
        _apply(FROM_AI)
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
        _unapply(FROM_AI)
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
        _apply(FROM_AI)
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
        _unapply(FROM_AI)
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
        _apply(FROM_AI)
    with pytest.raises(RuntimeError, match=r"AiBudget 행 3개가 이미 있다"):
        _unapply(FROM_AI)  # 0008 을 안 돌려 옛 표가 남아 있다 — 덮지 않고 멈춘다
    assert m.counter.objects.filter(rule_key=RULE).count() == 3


ODD_RATIO = Decimal("1399.99")  # 나누어 떨어지지 않는 비율 — 왕복의 올림이 드러난다


def test_a_real_round_trip_rounds_up_by_at_most_one_micro_dollar_per_row(
    old_shape: Any, tenants: tuple[Tenant, Tenant]
) -> None:
    """실제 그래프로 왕복한다 — 앞(0007) → 칸 삭제(0008) → 칸 재생성(0008 되돌림) → 되돌림(0007) →
    다시 앞. 되돌림은 비상 길이고 정본 복구는 덤프이므로 계약은 「왕복마다 행당 최대 1 마이크로달러
    올림」이다."""
    a, b = tenants
    m = _models(old_shape)
    _seed(m, a, b)
    with ratio_setting(ODD_RATIO):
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
