"""`kit_usage.0001_initial` 되돌림 — 표 다섯이 사라지고 다시 올리면 돌아온다."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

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
    executor = MigrationExecutor(connection)
    assert _tables() == TABLES
    executor.migrate([("kit_usage", None)])  # kit_usage 에 기대는 kit_ai 0006~ 도 함께 되돌아간다
    try:
        assert _tables() == set()
        executor.loader.build_graph()
        executor.migrate([("kit_usage", "0001_initial")])
        assert _tables() == TABLES
    finally:
        executor.loader.build_graph()  # 되돌린 앱 전부 끝점으로(post_migrate 신호 없이 — CPU)
        executor.migrate(list(executor.loader.graph.leaf_nodes()))
