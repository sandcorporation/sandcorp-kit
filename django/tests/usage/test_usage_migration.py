"""`kit_usage.0001_initial` 되돌림 — 표 넷이 사라지고 다시 올리면 돌아온다."""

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
}


def _tables() -> set[str]:
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor)) & TABLES


def test_initial_migration_rolls_back_and_forward() -> None:
    executor = MigrationExecutor(connection)
    assert _tables() == TABLES
    executor.migrate([("kit_usage", None)])
    assert _tables() == set()
    executor.loader.build_graph()
    executor.migrate([("kit_usage", "0001_initial")])
    assert _tables() == TABLES
