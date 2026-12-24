"""`HASH_CHAIN` — 벡터(정규 JSON·해시), 사슬 잇기, 끊김 검사 명령."""

from datetime import datetime
from io import StringIO
from itertools import pairwise
from typing import Any

import pytest
from booking.models import Student
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.models import AuditChainHead, AuditEvent
from sandcorp_kit.audit.record import without_nul
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.vectors import Case, cases, load

VECTOR = load("audit/hash-chain.json")


@pytest.mark.parametrize("case", cases(VECTOR, {"row"}))
def test_vector(case: Case) -> None:
    row: dict[str, Any] = case["row"]  # Any: JSON 경계
    at = datetime.fromisoformat(row["at"].replace("Z", "+00:00"))
    fields = {k: v for k, v in row.items() if k not in ("tenant", "at")}
    event = AuditEvent(**fields, tenant_id=row["tenant"], at=at)
    assert chain.hash_input(event) == row
    expect = case["expect"]
    assert set(expect) <= {"row_hash", "canonical"}
    if "canonical" in expect:
        assert chain.canonical(row).decode("utf-8") == expect["canonical"]
    assert chain.row_hash(event) == expect["row_hash"]


NUL_VECTOR = load("audit/nul-replace.json")


@pytest.mark.parametrize("case", cases(NUL_VECTOR, {"input", "input_pairs"}))
def test_nul_replace_vector(case: Case) -> None:
    """NUL 치환 규칙(spec/vectors/audit/nul-replace.json) — 객체 키 순서는 쌍 목록으로 고정한다."""
    if "input_pairs" in case:
        replaced = without_nul(dict(map(tuple, case["input_pairs"])))
        assert isinstance(replaced, dict)
        assert [list(pair) for pair in replaced.items()] == case["expect"]["pairs"]
    else:
        assert without_nul(case["input"]) == case["expect"]


def _verify(*args: str) -> str:
    out = StringIO()
    call_command("kit_audit_verify", *args, stdout=out)
    return out.getvalue()


@pytest.fixture
def rows() -> list[AuditEvent]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        kim = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        for n in range(2, 5):
            kim.name = f"가상 학생 {n}"
            kim.save()
    return list(AuditEvent.objects.order_by("chain_seq"))


@pytest.mark.django_db
def test_rows_link_to_previous_hash(rows: list[AuditEvent]) -> None:
    assert [r.chain_seq for r in rows] == [1, 2, 3, 4]
    assert rows[0].prev_hash == chain.GENESIS
    for prev, row in pairwise(rows):
        assert row.prev_hash == prev.row_hash
    head = AuditChainHead.objects.get(pk=rows[0].chain)
    assert (head.last_seq, head.last_hash) == (4, rows[-1].row_hash)
    assert rows[0].chain == f"change:{rows[0].tenant_id}"
    assert _verify() == f"ok {rows[0].chain} 4\n"


@pytest.mark.django_db
def test_changed_row_is_detected(rows: list[AuditEvent]) -> None:
    models.QuerySet.update(AuditEvent.objects.filter(pk=rows[1].pk), changes={"name": ["x", "y"]})
    with pytest.raises(CommandError) as raised:
        _verify()
    assert raised.value.returncode == 1


@pytest.mark.django_db
@pytest.mark.parametrize(("index", "reason"), [(1, "앞 행이 빠졌다"), (3, "끝 행이 빠졌다")])
def test_deleted_row_is_detected(rows: list[AuditEvent], index: int, reason: str) -> None:
    models.QuerySet.delete(AuditEvent.objects.filter(pk=rows[index].pk))
    out = StringIO()
    with pytest.raises(CommandError):
        call_command("kit_audit_verify", stdout=out)
    assert out.getvalue().startswith("BROKEN ")
    assert reason in out.getvalue()


@pytest.mark.django_db
@override_settings(SANDCORP_KIT={"TENANCY": "multi", "AUDIT": {"HASH_CHAIN": False}})
def test_chain_off_leaves_hash_columns_empty() -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        Student.objects.create(name="가상 학생", phone="010-0000-0001")
    event = AuditEvent.objects.get()
    assert (event.chain, event.chain_seq, event.row_hash) == ("", None, "")
    assert _verify() == ""


# ── 질의 수 상한(#192): 사슬 한 칸 붙이기 ───────────────────────────────────────


def _statements(queries: Any) -> list[str]:
    """세이브포인트 열기·닫기를 뺀 문장 목록 — 사슬 규칙이 쓰는 질의만."""
    skip = ("SAVEPOINT", "RELEASE SAVEPOINT", "ROLLBACK TO SAVEPOINT")
    sql = (q["sql"].replace("`", '"') for q in queries.captured_queries)  # MySQL 은 백틱
    return [text for text in sql if not text.startswith(skip)]


@pytest.mark.django_db
@override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUDIT": {"HASH_CHAIN": True}})
def test_appending_to_an_existing_chain_costs_lock_insert_update() -> None:
    """머리가 있는 사슬에 붙이는 데 질의 셋(잠그고 읽기·행 넣기·머리 고치기). MySQL 은 머리가 없는
    키를 잠그는 읽기가 틈 잠금이라 잠그지 않는 존재 확인이 하나 더 든다(spec/modules/audit.md)."""
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        Student.objects.create(name="가상 학생", phone="010-0000-0001")  # 사슬 머리를 만든다
        with CaptureQueriesContext(connection) as queries:
            Student.objects.create(name="가상 학생 둘", phone="010-0000-0002")
    statements = _statements(queries)
    heads = [s for s in statements if "kit_audit_chain_head" in s]
    selects = [s for s in heads if s.startswith("SELECT")]
    updates = [s for s in heads if s.startswith("UPDATE")]
    inserts = [s for s in statements if s.startswith('INSERT INTO "kit_audit_event"')]
    assert (len(selects), len(updates), len(inserts)) == (
        2 if connection.vendor == "mysql" else 1,
        1,
        1,
    )
    assert sum("FOR UPDATE" in s for s in selects) == (0 if connection.vendor == "sqlite" else 1)
