"""`kit_usage.0001_initial` 되돌림 — 표 다섯이 사라지고 다시 올리면 돌아온다."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from tests.migration_helpers import restore, rollback

pytestmark = pytest.mark.django_db(transaction=True)

TABLES = {
    "kit_usage_usagebucket",
    "kit_usage_usagecounter",
    "kit_usage_usagelimit",
    "kit_usage_usagereservation",
    "kit_usage_usagemigration",
}


def _tables() -> set[str]:
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor)) & TABLES


def test_initial_migration_rolls_back_and_forward() -> None:
    assert _tables() == TABLES
    # kit_usage 에 기대는 kit_ai 0006~ 도 함께 되돌아간다(그 표의 외래키가 kit_usage 표를 가리킨다)
    plan = rollback(
        MigrationExecutor(connection), [("kit_usage", None)], real_apps={"kit_usage", "kit_ai"}
    )
    try:
        assert _tables() == set()
    finally:
        restore(plan)  # 되돌린 앱 전부 끝점으로(post_migrate 신호 없이 — CPU)
    assert _tables() == TABLES
