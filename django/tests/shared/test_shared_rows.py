"""모듈 범위 공유 준비 틀(`shared_rows.py`, #192) — 열고·닫고·지문으로 새는 시험을 잡는다.

틀의 훅은 이미 쓰는 모듈(`test_ai_queue` 등 스물 몇 개)이 매 실행마다 돌린다 — 여기서는
`SharedRows` 를 직접 열어 바깥 트랜잭션·롤백·지문 검사를 본다. 공유를 연 채로는 다른 시험이 같은
연결에 얹히면 안 되므로 시험은 transactional(`transaction=True`)이고, 밖으로 새어 나간 행은 시험이
직접 지운다.
"""

from __future__ import annotations

import copy

import pytest
from django.db import connection, connections
from django.db.utils import load_backend

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.models import Tenant
from tests.shared_rows import SharedRows

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor not in ("postgresql", "mysql"),
        reason="공유 틀은 PostgreSQL·MySQL 에서만(다른 연결의 커밋을 본다)",
    ),
]


def _build() -> list[Tenant]:
    tenant = Tenant.objects.create(slug="shared-a", name="공유")
    record_change("shared.built", target_type="tenant", target_id=tenant.pk, changes={})
    return [tenant, Tenant.objects.create(slug="shared-b", name="둘")]


def _other_connection_sql(sql: str) -> None:
    """시험 연결과 따로 커밋되는 쓰기(롤백으로 안 돌아오는 쓰기)."""
    settings_dict = dict(connection.settings_dict)
    wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, "shared_leak")
    try:
        with wrapper.cursor() as cursor:
            cursor.execute(sql)
    finally:
        wrapper.close()


@pytest.fixture
def shared(request: pytest.FixtureRequest) -> SharedRows[list[Tenant]]:
    rows: SharedRows[list[Tenant]] = SharedRows(_build, None, "rows", __name__)
    request.addfinalizer(rows.close)
    return rows


def test_rows_live_in_an_outer_transaction_and_close_rolls_them_back(
    shared: SharedRows[list[Tenant]], request: pytest.FixtureRequest
) -> None:
    assert not Tenant.objects.exists()

    shared.open(request)

    assert connection.in_atomic_block and shared.is_open
    assert Tenant.objects.count() == 2 and shared.tables == sorted(shared.tables)
    assert {"kit_core_tenant", "kit_audit_event", "kit_audit_chain_head"} <= set(shared.tables)
    assert shared.changed() == []

    shared.close()

    assert not connection.in_atomic_block and not shared.is_open
    assert not Tenant.objects.exists()  # 롤백됐다 — 공유 행은 어디에도 남지 않는다


def test_the_copy_a_test_gets_is_independent_of_the_shared_value(
    shared: SharedRows[list[Tenant]], request: pytest.FixtureRequest
) -> None:
    shared.open(request)
    assert shared.value is not None

    mine = copy.deepcopy(shared.value)
    mine[0].name = "메모리만 바꿈"

    assert shared.value[0].name == "공유"
    assert Tenant.objects.get(slug="shared-a").name == "공유"


def test_a_change_the_savepoint_does_not_undo_is_caught(
    shared: SharedRows[list[Tenant]], request: pytest.FixtureRequest
) -> None:
    shared.open(request)
    Tenant.objects.filter(slug="shared-a").update(name="바뀜")  # 시험 세이브포인트 밖의 쓰기

    assert shared.changed() == ["kit_core_tenant"]


def test_a_committed_write_from_another_connection_is_caught(
    shared: SharedRows[list[Tenant]], request: pytest.FixtureRequest
) -> None:
    shared.open(request)
    _other_connection_sql(
        "INSERT INTO kit_core_tenant (id, slug, name, status, settings) "
        "VALUES ('leaked-id', 'leaked', '새어 나감', 'active', '{}')"
    )
    try:
        assert shared.changed() == ["kit_core_tenant"]
    finally:
        _other_connection_sql("DELETE FROM kit_core_tenant WHERE slug = 'leaked'")


def test_security_records_are_left_out_of_the_fingerprint(
    shared: SharedRows[list[Tenant]], request: pytest.FixtureRequest
) -> None:
    """보안 기록은 별도 연결로 커밋돼 시험이 끝나도 남는다(다음 시험 앞에서 지운다) — 지문 밖."""
    shared.open(request)
    tenant = shared.value[0] if shared.value else None
    assert tenant is not None
    _other_connection_sql(
        "INSERT INTO kit_audit_event (id, kind, at, actor_sub, actor_kind, actor_display, via, "
        "action, target_type, target_id, changes, meta, request_id, ip, result, chain, prev_hash, "
        "row_hash) VALUES ('sec-1', 'security', now(), '', '', '', '', 'x', '', '', '{}', '{}', "
        "'', '', 'denied', '', '', '')"
    )
    try:
        assert shared.changed() == []
    finally:
        _other_connection_sql("DELETE FROM kit_audit_event WHERE id = 'sec-1'")
    assert AuditEvent.objects.filter(kind="change").exists()


def test_a_dead_connection_counts_as_changed(
    shared: SharedRows[list[Tenant]], request: pytest.FixtureRequest
) -> None:
    shared.open(request)
    connections["default"].close()  # 시험이 연결을 닫으면 바깥 트랜잭션의 행이 사라진다

    assert shared.changed() != []
    shared.close()
