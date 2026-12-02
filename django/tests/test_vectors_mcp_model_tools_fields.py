"""`spec/vectors/mcp/2025-11-25/model-tools-fields.json` 실행기 — 쓰기 필드·미리보기의 필드 공개."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from booking.models import Student
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.fields import install_pii_policy, pii_policy
from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mcp.registry import ToolContext
from sandcorp_kit.mcp.toolset import ModelToolset
from tests.vectors import Case, cases, load

VECTOR = load("mcp/2025-11-25/model-tools-fields.json")
SCOPES = {"read": "student.read", "write": "student.update"}

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _without_privacy() -> Iterator[None]:
    """이 벡터는 M0 필드 공개만 본다 — 개인정보 마스킹(privacy)은 `tests/test_privacy_*` 가 본다."""
    previous = pii_policy()
    install_pii_policy(None)
    yield
    install_pii_policy(previous)


def _toolset(list_fields: list[str], write_fields: list[str]) -> ModelToolset:
    service = SimpleNamespace(update=lambda principal, pk, values: Student.objects.get(pk=pk))
    listing = ListSpec(Student, fields=list_fields)
    return ModelToolset(Student, listing, scopes=SCOPES, write_fields=write_fields, service=service)


@pytest.mark.parametrize(
    "case", cases(VECTOR, {"list_fields", "write_fields", "scopes", "arguments"})
)
def test_mcp_model_tools_fields(case: Case) -> None:
    expect = case["expect"]
    if expect["registration_error"]:
        with pytest.raises(ImproperlyConfigured):
            _toolset(case["list_fields"], case["write_fields"])
        return
    update = next(
        t
        for t in _toolset(case["list_fields"], case["write_fields"]).tools()
        if t.name == "update_student"
    )
    tenant = Tenant.objects.create(slug="hanbit", name="hanbit")
    with with_tenant(tenant):
        student = Student.objects.create(name="Student A", phone="010-0000-0001")
        principal = Principal(
            iss="kit",
            sub="u1",
            kind="user",
            via="mcp",
            user_id="u1",
            client_id="claude",
            tenant_id=str(tenant.pk),
            scopes=frozenset(case["scopes"]),
        )
        ctx = ToolContext(principal, tenant, FixedClock(datetime(2026, 3, 1, tzinfo=UTC)), "r1")
        assert update.preview is not None
        shown = update.preview(ctx, update.args(id=student.pk, **case["arguments"]))
    assert shown == {"id": student.pk, **expect["preview"]}
