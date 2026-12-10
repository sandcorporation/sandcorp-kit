"""`kit_slack.0001_initial` 되돌림 — 표 둘이 사라지고 다시 올리면 돌아온다."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from tests.migration_helpers import restore, rollback

pytestmark = pytest.mark.django_db(transaction=True)

TABLES = {"kit_slack_slackinstallation", "kit_slack_slackcard"}


def _tables() -> set[str]:
    with connection.cursor() as cursor:
        return set(connection.introspection.table_names(cursor)) & TABLES


def test_initial_migration_rolls_back_and_forward() -> None:
    assert _tables() == TABLES
    plan = rollback(MigrationExecutor(connection), [("kit_slack", None)])
    try:
        assert _tables() == set()
    finally:
        restore(plan)
    assert _tables() == TABLES
