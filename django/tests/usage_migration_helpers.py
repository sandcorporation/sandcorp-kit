"""ai 원화 데이터 USD 이전 시험의 도우미 — `tests/ai/test_usage_migration*.py` 가 함께 쓴다."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import from_ai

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


def _reset_old_shape() -> None:
    """옛 원화 모양으로 되돌린다 — 행을 지우고, 0008 을 되돌리고(칸·표를 다시 만든다), 0007 은 적용
    기록만 지운다(행이 없어 되돌릴 자료가 없다)."""
    _wipe()
    executor = MigrationExecutor(connection)
    applied = executor.loader.applied_migrations
    if DROP in applied:
        _unapply(DROP)
    if FROM_AI in applied:
        executor.recorder.record_unapplied(*FROM_AI)


def _forward(apps: Any) -> None:  # Any: 이력 모델 apps
    """0007 의 앞 — `migrate` 가 부르는 그 함수를 적용 기록 없이 부른다."""
    from_ai.forward(apps, SimpleNamespace(connection=connection))


def _backward(apps: Any) -> None:  # Any: 이력 모델 apps
    from_ai.backward(apps, SimpleNamespace(connection=connection))
