"""`spec/vectors/core/ext/bindings.json` — 테넌트 바인딩·기록 해석(X04). Spring S01 도 같은 벡터."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any, cast

import pytest
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.ext import Adapter
from sandcorp_kit.core.ext.bindings import bind
from sandcorp_kit.core.ext.errors import SlotMisconfigured
from sandcorp_kit.core.models import SlotBinding, Tenant
from sandcorp_kit.notify.slots import channel
from tests.vectors import Case, cases, load

VECTOR = load("core/ext/bindings.json")
FAKE_ALL = dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")
SLOT = "notify.channel"


def _within(tenants: dict[str, Tenant], slug: str | None) -> Any:  # Any: 문맥 관리자
    return nullcontext() if slug is None else with_tenant(tenants[slug])


@pytest.mark.django_db
@pytest.mark.parametrize("case", cases(VECTOR, {"bind", "row", "resolve", "recorded", "demo_mode"}))
def test_bindings_vector(case: Case) -> None:
    kit = {
        "TENANCY": "multi",
        "DEMO_MODE": bool(case.get("demo_mode")),
        "SLOTS": {SLOT: FAKE_ALL},
        "ADAPTERS": VECTOR["fixtures"]["adapters"],
    }
    tenants = {s: Tenant.objects.create(slug=s, name=s) for s in ("hanbit", "saessak")}
    expect = case["expect"]
    with override_settings(SANDCORP_KIT=kit):
        if "row" in case:
            r = case["row"]
            with with_tenant(tenants[r["tenant"]]):
                SlotBinding(
                    slot=SLOT, key=r["key"], adapter=r["adapter"], account=r["account"],
                    updated_at=now(),
                ).save()  # fmt: skip
        if "bind" in case:
            b = case["bind"]
            try:
                bind(tenants[b["tenant"]], SLOT, b["key"], b["adapter"], b["account"])
            except KitError as error:
                assert (error.code, error.status) == (expect["error"], expect["status"])
                assert dict(error.fields) == expect.get("fields", error.fields)
                security = AuditEvent.objects.filter(kind="security").exists()
                assert security == expect.get("security", False)
                return
        try:
            if "resolve" in case:
                r = case["resolve"]
                with _within(tenants, r["tenant"]):
                    found = channel.resolve(r["key"])
                    assert channel.describe(r["key"]).source == expect["source"]
            else:
                r = case["recorded"]
                found = channel.resolve_recorded(
                    r["key"],
                    tenant=tenants[r["tenant"]],
                    adapter=r["adapter"],
                    account_id=r["account_id"],
                )
        except SlotMisconfigured as error:
            assert type(error).__name__ == expect["error"]
            return
    assert "error" not in expect
    assert cast(Adapter, found).account.id == expect["account_id"]
