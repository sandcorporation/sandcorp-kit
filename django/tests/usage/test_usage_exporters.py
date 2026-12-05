"""Slot `usage.exporter` — langfuse(Outbox push)·prometheus(`GET /kit/usage/metrics` pull)·fake."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from django.test import Client

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.ext import AccountRef
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.usage import service
from sandcorp_kit.usage.fakes import FakeExporter
from sandcorp_kit.usage.langfuse import LangfuseExporter
from sandcorp_kit.usage.models import UsageBucket
from sandcorp_kit.usage.slots import exporter
from sandcorp_kit.usage.values import Amounts, Usage
from tests.people import login, member
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
METRICS = "/kit/usage/metrics"


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _record(tenant: Tenant, model: str = "fake:demo-small") -> None:
    with use_clock(FixedClock(NOON)), with_tenant(tenant):
        service.record(
            principal(tenant), call_type="chat", model=model, usage=Usage(input=100, output=50)
        )


def test_empty_slots_do_not_export_and_do_not_fail(hanbit: Tenant) -> None:
    with usage_rules():
        _record(hanbit)
    assert Outbox.objects.filter(topic="usage.export").count() == 0
    with with_tenant(hanbit):
        assert UsageBucket.objects.get().requests == 1  # 어댑터 없이 모듈이 돈다


def test_record_and_settle_enqueue_in_the_same_transaction_and_worker_delivers(
    hanbit: Tenant,
) -> None:
    fake = FakeExporter()
    with usage_rules(), exporter.override({"langfuse": fake}):
        _record(hanbit)
        with use_clock(FixedClock(NOON)), with_tenant(hanbit):
            held = service.reserve(
                principal(hanbit),
                call_type="chat",
                model="fake:demo-small",
                amounts=Amounts(tokens=200, cost_usd=Decimal("0.01")),
            )
            service.settle(held, Usage(input=10, output=5))
        assert Outbox.objects.filter(topic="usage.export").count() == 2
        assert worker.run_once("w").done == 2
    by_kind = {str(e["kind"]): e for e in fake.pushed}
    assert sorted(by_kind) == ["record", "settle"]
    assert by_kind["record"]["input_tokens"] == 100 and by_kind["record"]["cost_usd"] == "0.001050"
    assert by_kind["settle"]["model"] == "fake:demo-small"


def test_outside_failure_does_not_block_recording_and_the_row_is_retried(hanbit: Tenant) -> None:
    fake = FakeExporter(fail=[Transient("바깥이 죽었다")])
    with usage_rules(), exporter.override({"langfuse": fake}):
        _record(hanbit)  # 기록은 성공한다
        with with_tenant(hanbit):
            assert UsageBucket.objects.get().requests == 1
        assert worker.run_once("w").retried == 1 and fake.pushed == []
        row = Outbox.objects.get(topic="usage.export")
        assert row.status == "pending"
        Outbox.objects.update(due_at=NOON)  # 재시도 시각을 당긴다
        with use_clock(FixedClock(NOON)):
            assert worker.run_once("w").done == 1
    assert len(fake.pushed) == 1


def test_a_rolled_back_record_leaves_no_export_row(hanbit: Tenant) -> None:
    from django.db import transaction

    with (
        usage_rules(),
        exporter.override({"langfuse": FakeExporter()}),
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        _record(hanbit)
        raise RuntimeError("바깥 트랜잭션이 롤백된다")
    assert Outbox.objects.filter(topic="usage.export").count() == 0


def test_langfuse_posts_one_ingestion_event_with_a_basic_credential() -> None:
    net = FakeNetwork({"langfuse.example": ["93.184.215.14"]})
    net.reply("https://langfuse.example/api/public/ingestion", status=207, json={"errors": []})
    options = {"HOST": "https://langfuse.example", "PUBLIC_KEY": "pk", "SECRET_KEY": "sk"}
    sender = LangfuseExporter(
        options,
        account=AccountRef("usage.exporter", "langfuse", "default", "default"),
        transport=LangfuseExporter.transmitter(options, network=net.network),
    )
    sender.push(
        {
            "event_id": "e1",
            "kind": "record",
            "date": "2026-03-10",
            "call_type": "chat",
            "model": "fake:m",
            "subject": "",
            "requests": 1,
            "input_tokens": 3,
            "output_tokens": 4,
            "cached_tokens": 0,
            "cost_usd": "0.1",
        }
    )
    (call,) = net.calls
    sent = json.loads(call.body)
    assert sent["batch"][0]["id"] == "e1" and sent["batch"][0]["body"]["usage"]["input"] == 3
    assert {k.lower(): v for k, v in call.headers}["authorization"].startswith("Basic ")


def test_metrics_pull_renders_bucket_sums_without_subject_or_date(hanbit: Tenant) -> None:
    with usage_rules():
        _record(hanbit)
        _record(hanbit)
        _record(hanbit, "mystery")  # 단가 없음
        admin = login(member(hanbit, "admin", "admin"))
        with exporter.override({"prometheus": FakeExporter()}):
            got = admin.get(METRICS, headers=HANBIT)
    assert got.status_code == 200, got.content
    assert got["Content-Type"].startswith("text/plain; version=0.0.4")
    text = got.content.decode()
    labels = 'tenant="hanbit",call_type="chat",model="fake:demo-small"'
    assert f"kit_usage_requests_total{{{labels}}} 2" in text
    assert f"kit_usage_input_tokens_total{{{labels}}} 200" in text
    assert 'model="mystery"} 1' in text
    assert "subject" not in text and "date" not in text


def test_metrics_is_closed_without_the_scope_unbound_and_across_tenants(hanbit: Tenant) -> None:
    other = Tenant.objects.create(slug="dasom", name="다솜")
    with usage_rules():
        _record(other)
        teacher = login(member(hanbit, "teacher", "staff"))  # usage.metrics 없음
        admin = login(member(hanbit, "admin", "admin"))
        with exporter.override({"prometheus": FakeExporter()}):
            assert teacher.get(METRICS, headers=HANBIT).status_code == 403
            assert Client().get(METRICS, headers=HANBIT).status_code in (401, 403)
            assert "demo-small" not in admin.get(METRICS, headers=HANBIT).content.decode()
        assert admin.get(METRICS, headers=HANBIT).status_code == 404  # 바인딩이 없으면 꺼져 있다
