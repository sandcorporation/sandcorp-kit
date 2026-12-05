"""상태 전이표 바탕(spec/modules/core.md 「상태 전이표」, M0.2 ②) — 시험 모델 `Ticket` 으로 본다."""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.contrib import admin
from django.db import connection
from django.db.models import Model, Q

from sandcorp_kit.core.checks import check_state_machines, state_admin_problems
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.errors import KitConfigError, NotFound
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.transitions import (
    ANY,
    DONE,
    MACHINES,
    OPEN,
    Edge,
    IllegalTransition,
    StateMachine,
)
from tests.kit_testapp.models import TICKET, Ticket
from tests.vectors import load

START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
VECTOR = load("core/transitions/kit-testapp-ticket.json")


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


def _status(pk: int) -> str:
    return Ticket.objects.get(pk=pk).status


# --- 선언·내보내기 ---


def test_registered_and_table_matches_vector() -> None:
    assert MACHINES[("kit_testapp.Ticket", "status")] is TICKET
    assert TICKET.as_table() == VECTOR["table"]
    assert TICKET.problems() == []


@pytest.mark.parametrize(
    ("current", "edge", "ok"),
    [
        ("pending", "claim", True),
        ("running", "claim", True),
        ("done", "claim", False),
        ("pending", "finish", False),
        ("done", "fail", True),  # ANY
        ("dead", "requeue", True),
        ("running", "requeue", False),
    ],
)
def test_can_and_check(current: str, edge: str, ok: bool) -> None:
    assert TICKET.can(current, edge) is ok
    if ok:
        TICKET.check(current, edge)
        return
    with pytest.raises(IllegalTransition) as caught:
        TICKET.check(current, edge)
    assert (caught.value.code, caught.value.extra) == (
        "illegal_transition",
        {"current": current, "edge": edge},
    )


def test_unknown_edge_is_config_error() -> None:
    with pytest.raises(KitConfigError):
        TICKET.can("pending", "nope")


def test_check_initial() -> None:
    TICKET.check_initial("pending")
    with pytest.raises(IllegalTransition) as caught:
        TICKET.check_initial("done")
    assert caught.value.extra == {"current": "done", "edge": "create"}


def test_check_initial_imported_states_only_for_import() -> None:
    """`imported` — 앱 이전 가져오기만 initial 밖 상태로 새 행을 쓴다(inquiry.md 「앱 이전 길」)."""
    machine = copy.copy(TICKET)
    machine.imported = frozenset({"done"})
    assert machine.problems() == []
    machine.check_initial("pending", imported=True)
    machine.check_initial("done", imported=True)
    with pytest.raises(IllegalTransition) as plain:  # 보통의 새 행은 initial 만
        machine.check_initial("done")
    assert plain.value.extra == {"current": "done", "edge": "create"}
    with pytest.raises(IllegalTransition):  # 선언하지 않은 상태는 가져오기에도 막힌다
        machine.check_initial("failed", imported=True)
    row = Ticket()
    machine.check_initial("done", row, imported=True)
    assert row.status == "done"
    assert TICKET.imported == frozenset()  # 선언하지 않으면 비어 있다


def test_unknown_imported_state_is_a_problem() -> None:
    machine = copy.copy(TICKET)
    machine.imported = frozenset({"ghost"})
    assert machine.problems() == ["imported 의 모르는 상태 ghost"]


KEY = ("kit_testapp.Ticket", "status")
BAD = [
    "kinds 가 열거형과 다르다(빠짐 ['dead'], 남음 [])",
    "모르는 분류 running: sleeping",
    "initial 의 모르는 상태 draft",
    "간선 lost: 모르는 도착 상태 nowhere",
    "간선 lost: 모르는 출발 상태 ghost",
    "간선 reopen: 끝 상태 ['done'] 에서 나간다(manual 아님)",
]


def _bad_copy() -> StateMachine:
    bad = copy.copy(TICKET)
    bad.kinds = {"pending": OPEN, "running": "sleeping", "done": DONE, "failed": DONE}  # type: ignore[dict-item]
    bad.initial = frozenset({"pending", "draft"})
    bad.edges = {
        "reopen": Edge({"done"}, "pending"),
        "lost": Edge({"ghost"}, "nowhere"),
        "kill": Edge(ANY, "failed"),
    }
    return bad


def test_redeclare_same_key_updates() -> None:
    """같은 (모델, 필드) 다시 선언 — 모듈 재적재로 보고 갱신(M0.1 MACHINES identity)."""
    for_this_test(MACHINES.override({}))
    again = StateMachine(Ticket, kinds=TICKET.kinds, initial=TICKET.initial, edges=TICKET.edges)
    assert MACHINES[KEY] is again


# --- 선언 검증(validate) — 선언·replace·override 모두, 그리고 E111 ---


def test_bad_declaration_refused_at_every_entrance() -> None:
    with pytest.raises(KitConfigError) as caught:
        StateMachine(
            Ticket,
            kinds={"pending": OPEN, "running": "sleeping", "done": DONE, "failed": DONE},  # type: ignore[dict-item]
            initial={"pending", "draft"},
            edges={
                "reopen": Edge({"done"}, "pending"),
                "lost": Edge({"ghost"}, "nowhere"),
                "kill": Edge(ANY, "failed"),
            },
        )
    assert str(caught.value) == "전이표 kit_testapp.Ticket.status: " + "; ".join(BAD)
    bad = _bad_copy()
    assert bad.problems() == BAD
    with pytest.raises(KitConfigError, match="끝 상태"):
        MACHINES.register(KEY, bad, replace=True)
    with pytest.raises(KitConfigError, match="끝 상태"):
        MACHINES.override({KEY: bad})
    assert MACHINES[KEY] is TICKET
    assert check_state_machines(None) == []  # 틀린 전이표는 등록부에 들어가지 못한다


def test_e111_clean_with_registered_machines() -> None:
    assert check_state_machines(None) == []


# --- 조건부 UPDATE ---


@pytest.mark.django_db
def test_transition_writes_target_and_fields(clock: FixedClock) -> None:
    pk = Ticket.objects.create().pk
    assert TICKET.transition(Ticket.objects, pk, "claim", attempts=1, note="w1") == 1
    row = Ticket.objects.get(pk=pk)
    assert (row.status, row.attempts, row.note) == ("running", 1, "w1")


@pytest.mark.django_db
def test_state_field_in_fields_is_config_error(clock: FixedClock) -> None:
    """`**fields` 로 상태 칸을 주면 도착 상태를 덮는다 — 설정 오류로 막고 아무것도 쓰지 않는다."""
    row = Ticket.objects.create()
    for call in (
        lambda: TICKET.transition(Ticket.objects, row.pk, "claim", status="done"),
        lambda: TICKET.transition_or_raise(Ticket.objects, row.pk, "claim", status="done"),
        lambda: TICKET.mirror(row, "claim", status="done"),
    ):
        with pytest.raises(KitConfigError, match="상태 칸"):
            call()
    assert (_status(row.pk), row.status) == ("pending", "pending")


@pytest.mark.django_db
def test_transition_wrong_source_changes_nothing(clock: FixedClock) -> None:
    pk = Ticket.objects.create(status="done").pk
    assert TICKET.transition(Ticket.objects, pk, "finish") == 0
    assert _status(pk) == "done"


@pytest.mark.django_db
def test_transition_guard_mismatch_changes_nothing(clock: FixedClock) -> None:
    pk = Ticket.objects.create(status="running", note="w1").pk
    assert TICKET.transition(Ticket.objects, pk, "finish", guard=Q(note="w2")) == 0
    assert TICKET.transition(Ticket.objects, pk, "finish", guard=Q(note="w1")) == 1
    assert _status(pk) == "done"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("locked", "changed"),
    [(timedelta(seconds=1), 0), (timedelta(0), 1), (timedelta(seconds=-1), 1), (None, 1)],
)
def test_claim_reclaims_only_expired_lease(
    clock: FixedClock, locked: timedelta | None, changed: int
) -> None:
    until = None if locked is None else START + locked
    pk = Ticket.objects.create(status="running", locked_until=until).pk
    assert TICKET.transition(Ticket.objects, pk, "claim") == changed


@pytest.mark.django_db
def test_now_follows_clock(clock: FixedClock) -> None:
    pk = Ticket.objects.create(status="running", locked_until=START + timedelta(minutes=5)).pk
    assert TICKET.transition(Ticket.objects, pk, "claim") == 0
    clock.advance(300)
    assert TICKET.transition(Ticket.objects, pk, "claim") == 1


@pytest.mark.django_db
def test_any_edge_from_terminal(clock: FixedClock) -> None:
    pk = Ticket.objects.create(status="done").pk
    assert TICKET.transition(Ticket.objects, pk, "fail") == 1
    assert _status(pk) == "failed"


@pytest.mark.django_db
def test_transition_or_raise(clock: FixedClock) -> None:
    pk = Ticket.objects.create(status="running").pk
    assert TICKET.transition_or_raise(Ticket.objects, pk, "finish") == 1
    with pytest.raises(IllegalTransition) as caught:
        TICKET.transition_or_raise(Ticket.objects, pk, "finish")
    assert caught.value.extra == {"current": "done", "edge": "finish"}
    with pytest.raises(NotFound):
        TICKET.transition_or_raise(Ticket.objects, pk + 100, "finish")


# --- 경합(실제 DB) ---


@pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 결과는 PostgreSQL·MySQL")
@pytest.mark.django_db(transaction=True)
def test_concurrent_claim_only_one_wins() -> None:
    pk = Ticket.objects.create().pk
    gate = threading.Barrier(4)
    results: list[int] = []
    lock = threading.Lock()

    def claim(worker: str) -> None:
        try:
            with use_clock(FixedClock(START)):
                gate.wait(5)
                changed = TICKET.transition(
                    Ticket.objects,
                    pk,
                    "claim",
                    note=worker,
                    locked_until=START + timedelta(minutes=5),
                )
                with lock:
                    results.append(changed)
        finally:
            connection.close()

    threads = [threading.Thread(target=claim, args=(f"w{i}",)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(results) == [0, 0, 0, 1]
    assert _status(pk) == "running"


class _ReadOnlyStatus(admin.ModelAdmin):  # type: ignore[type-arg]
    readonly_fields = ("status",)


def test_admin_with_editable_state_is_e121() -> None:
    site = admin.AdminSite()
    registry: dict[type[Model], admin.ModelAdmin[Any]] = {
        Ticket: admin.ModelAdmin(Ticket, site),  # 전이표(MACHINES) 대상
        Outbox: admin.ModelAdmin(Outbox, site),  # 아직 옮기지 않은 대상(UNMOVED)
    }

    problems = state_admin_problems(registry)

    assert [(p.id, p.obj) for p in problems] == [
        ("kit_core.E121", registry[Outbox]),
        ("kit_core.E121", registry[Ticket]),
    ]


def test_admin_with_readonly_state_passes() -> None:
    site = admin.AdminSite()
    registry: dict[type[Model], admin.ModelAdmin[Any]] = {
        Ticket: _ReadOnlyStatus(Ticket, site),
        Outbox: _ReadOnlyStatus(Outbox, site),
        Tenant: admin.ModelAdmin(Tenant, site),  # 대상 밖
    }

    assert state_admin_problems(registry) == []
