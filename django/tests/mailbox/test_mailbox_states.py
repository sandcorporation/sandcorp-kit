"""연결 전이표(벡터 `spec/vectors/mailbox/transitions.json`)와 마이그레이션 되돌림."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from sandcorp_kit.core.transitions import IllegalTransition
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.states import CONNECTIONS
from tests.migration_helpers import Plan, restore, rollback
from tests.vectors import load

STATES = ("connected", "needs_reconnect", "disconnected")
EDGES = ("mark_invalid", "reconnect", "disconnect")
ALLOWED = {
    ("connected", "mark_invalid"),
    ("needs_reconnect", "reconnect"),
    ("connected", "disconnect"),
    ("needs_reconnect", "disconnect"),
}


def test_table_matches_vector() -> None:
    assert CONNECTIONS.as_table() == load("mailbox/transitions.json")


def test_every_state_has_a_kind_and_the_table_has_no_problems() -> None:
    assert set(CONNECTIONS.kinds) == {s.value for s in MailConnection.Status} == set(STATES)
    assert CONNECTIONS.problems() == []


@pytest.mark.parametrize(("source", "edge"), sorted(ALLOWED))
def test_allows_the_table_moves(source: str, edge: str) -> None:
    assert CONNECTIONS.can(source, edge)


@pytest.mark.parametrize(
    ("source", "edge"), [(s, e) for s in STATES for e in EDGES if (s, e) not in ALLOWED]
)
def test_rejects_moves_outside_the_table(source: str, edge: str) -> None:
    with pytest.raises(IllegalTransition):
        CONNECTIONS.check(source, edge)


def test_a_new_connection_starts_only_connected() -> None:
    CONNECTIONS.check_initial("connected")
    for state in ("needs_reconnect", "disconnected"):
        with pytest.raises(IllegalTransition):
            CONNECTIONS.check_initial(state)


@pytest.mark.django_db(transaction=True)
def test_initial_migration_reverses_and_reapplies() -> None:
    tables = {"kit_mailbox_mailconnection", "kit_mailbox_mailconnectstate"}
    executor = MigrationExecutor(connection)
    done: Plan = []
    try:
        rollback(executor, [("kit_mailbox", None)], done)
        assert not tables & set(connection.introspection.table_names())
    finally:
        restore(done)
    assert tables <= set(connection.introspection.table_names())
