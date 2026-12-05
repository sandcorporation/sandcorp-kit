"""데모 시나리오 — 옛 원화 모양으로 쌓인 한 달치 ai 데이터를 USD 로 옮긴 뒤 같은 달 합이 맞는다.

멈춘 배포에서 `migrate` 가 `kit_ai.0007_usage_from_ai`(KRW → USD)와
`kit_ai.0008_drop_krw` 를 돌린다.
원장이 보는 이번 달 예산(`/kit/ai/budget`)의 `spent_usd` 는 같은 달 실행 기록(`/kit/ai/runs`)의
`cost_usd` 합과 같고, 원화 칸(`spent_krw`)은 표시 환율로 곱한 값이다.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.people import login, member

pytestmark = pytest.mark.django_db(transaction=True)

FROM_AI = ("kit_ai", "0007_usage_from_ai")
DROP = ("kit_ai", "0008_drop_krw")
HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00
D = Decimal


def _step(keys: tuple[tuple[str, str], ...], *, back: bool) -> None:
    executor = MigrationExecutor(connection)
    for key in keys:
        applied = key in executor.loader.applied_migrations
        if applied == back:
            before = executor.loader.project_state(key, at_end=False)
            node = executor.loader.graph.nodes[key]
            (executor.unapply_migration if back else executor.apply_migration)(before, node)


@pytest.fixture
def old_shape() -> Iterator[Any]:  # Any: 이력 모델 apps
    """옛 원화 모양(`kit_ai.0006`) — 끝나면 끝점으로 되돌린다."""
    _step((DROP, FROM_AI), back=True)
    apps = MigrationExecutor(connection).loader.project_state(FROM_AI, at_end=False).apps
    try:
        yield apps
    finally:
        with connection.cursor() as cursor:
            tables = set(connection.introspection.table_names(cursor))
            for table in ("kit_ai_airun", "kit_ai_aibudget", "kit_usage_usagecounter"):
                if table in tables:
                    cursor.execute(f"DELETE FROM {table}")
            cursor.execute("DELETE FROM kit_usage_usagemigration")
        _step((FROM_AI, DROP), back=False)


def _old_run(apps: Any, tenant: Tenant, krw: str) -> None:  # Any: 이력 모델 apps
    apps.get_model("kit_ai", "AiRun").objects.create(
        tenant_id=tenant.pk,
        purpose="summary.daily",
        provider="fake",
        model="demo-small",
        input_digest="d",
        month="2026-03",
        status="ok",
        principal="director",
        principal_kind="user",
        cost_krw=D(krw),
        settled_at=NOON,
        created_at=NOON,
    )


def test_old_krw_month_total_matches_in_usd_after_the_migration(old_shape: Any) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    director = login(member(hanbit, "director", "admin"))
    for krw in ("700", "350.7"):
        _old_run(old_shape, hanbit, krw)
    old_shape.get_model("kit_ai", "AiBudget").objects.create(
        tenant_id=hanbit.pk, month="2026-03", spent=D("1050.7"), reserved=0
    )
    kit = {**settings.SANDCORP_KIT}
    kit["USAGE"] = {**cast(dict[str, object], kit["USAGE"]), "MIGRATE_KRW_PER_USD": 1400}
    with override_settings(SANDCORP_KIT=kit):
        _step((FROM_AI, DROP), back=False)  # 멈춘 배포에서 migrate — 옮기고 옛 칸·표를 지운다
    with use_clock(FixedClock(NOON)):
        month = director.get("/kit/ai/budget", headers=HANBIT).json()
        runs = director.get("/kit/ai/runs?purpose=summary.daily", headers=HANBIT).json()["data"]
    assert sorted(run["cost_usd"] for run in runs) == ["0.250500", "0.500000"]
    assert month["month"] == "2026-03"
    assert D(month["spent_usd"]) == sum((D(run["cost_usd"]) for run in runs), D(0)) == D("0.7505")
    assert (month["spent_usd"], month["reserved_usd"]) == ("0.750500", "0.000000")
    assert month["spent_krw"] == "1051"  # 표시 환율 1400 × 0.7505 = 1050.7 → 원 단위 반올림
