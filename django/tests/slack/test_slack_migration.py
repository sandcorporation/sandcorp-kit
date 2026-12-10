"""`kit_slack` 마이그레이션 되돌림 — 표가 사라지고 다시 올리면 돌아온다."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from tests.migration_helpers import restore, rollback

pytestmark = pytest.mark.django_db(transaction=True)

TABLES = {"kit_slack_slackinstallation", "kit_slack_slackcard", "kit_slack_slackinstallstate"}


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


def _columns() -> set[str]:
    with connection.cursor() as cursor:
        return {
            c.name
            for c in connection.introspection.get_table_description(
                cursor, "kit_slack_slackinstallation"
            )
        }


def test_install_state_migration_rolls_back_to_the_first_one() -> None:
    plan = rollback(MigrationExecutor(connection), [("kit_slack", "0001_initial")])
    try:
        assert _tables() == TABLES - {"kit_slack_slackinstallstate"}
        assert "disconnected_at" not in _columns()
    finally:
        restore(plan)
    assert _tables() == TABLES and "disconnected_at" in _columns()


def test_token_invalid_migration_rolls_back_to_the_install_state_one() -> None:
    assert {"reconnect_reason", "reconnect_needed_at"} <= _columns()
    plan = rollback(MigrationExecutor(connection), [("kit_slack", "0002_install_state_disconnect")])
    try:
        assert not {"reconnect_reason", "reconnect_needed_at"} & _columns()
        assert "disconnected_at" in _columns()
    finally:
        restore(plan)
    assert {"reconnect_reason", "reconnect_needed_at"} <= _columns()
