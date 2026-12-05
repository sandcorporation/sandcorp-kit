"""데모 시나리오 13 — 사용량·한도 한 바퀴(M17, design.md §7).

한 시험이 처음부터 끝까지 지난다(외부 호출 없음 — fake):

1. 데모 AI 요약 한 번 + 앱이 부른 kit 밖 호출 하나(`usage.record`, 단가표에 없는 모델)
   → `GET /kit/usage/summary` 가 용도·모델·날짜별 합과 `unpriced_requests` 1 을 낸다.
2. 채팅 경로 규칙(방문자 분당 3)의 네 번째 호출은 429 + `Retry-After`, 다른 방문자·학원은 통과.
3. 원장이 `PUT /kit/usage/limits/<규칙>` 으로 한 학원의 값을 올리면 그 학원만 통과하고(다른 학원은
   그대로 429) 감사가 한 행 남는다. AI 주체의 값 쓰기는 거부된다.
4. 월 비용 한도 직전에서 AI 요약 → `budget_exceeded` `AiRun` + 429(제공자 호출 0).
5. 응답 없이 끝난 호출은 만료 작업이 예약액으로 확정한다(`estimated_cost_usd`, `AiRun` error).
6. 가격 대조(fake 원천)는 차이를 찍되 표는 그대로, 다시 계산은 dry-run 이 쓰기 0, `--apply` 가
   비용만 바꾼다.

옛 원화 모양 데이터를 이전한 뒤 같은 달 합이 USD 로 맞는 마지막 걸음은 마이그레이션을 되돌렸다
다시 올려야 해서(시험 한도 안에 같이 못 든다) 같은 시나리오의 `test_usage_migration_demo.py`
가 한다.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from typing import Any, cast

import pytest
from django.conf import settings
from django.core.management import call_command
from django.test import Client, override_settings

from sandcorp_kit.ai.llm import LlmRequest, LlmResponse
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import limits, service
from sandcorp_kit.usage.fakes import FakePriceSource
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from sandcorp_kit.usage.pricing import Price
from sandcorp_kit.usage.service import Usage
from sandcorp_kit.usage.slots import price_source
from tests.people import login, member
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
DAON = {"X-Tenant": "daon"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00
D = Decimal


@dataclass
class World:
    hanbit: Tenant
    daon: Tenant
    director: Client
    teacher: Client
    daon_teacher: Client


@dataclass
class Rows:
    hanbit: Tenant
    daon: Tenant
    director: Membership
    teacher: Membership
    daon_teacher: Membership


def _build_world() -> Rows:
    with use_clock(FixedClock(NOON)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        daon = Tenant.objects.create(slug="daon", name="다온")
        return Rows(
            hanbit,
            daon,
            member(hanbit, "director", "admin"),
            member(hanbit, "teacher", "staff"),
            member(daon, "daon_teacher", "staff"),
        )


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    with use_clock(FixedClock(NOON)):
        yield World(
            rows.hanbit,
            rows.daon,
            login(rows.director),
            login(rows.teacher),
            login(rows.daon_teacher),
        )


world = shared_fixture(_build_world, _enter_world, name="world")


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    value = FakeProvider()
    with llm_provider.override({"fake": value}):
        yield value


def _chat(client: Client, headers: dict[str, str], visitor: str) -> tuple[int, str | None]:
    reply = client.post("/api/chat", headers={**headers, "X-Visitor-Id": visitor})
    return reply.status_code, reply.get("Retry-After")


def _put(client: Client, rule: str, limit: int) -> int:
    return client.put(
        f"/kit/usage/limits/{rule}",
        data={"limit": limit, "reason": "시나리오"},
        content_type="application/json",
        headers=HANBIT,
    ).status_code


def _summary(client: Client) -> dict[str, object]:
    return cast(
        dict[str, object],
        client.get("/kit/usage/summary?group_by=call_type,model,date", headers=HANBIT).json(),
    )


def _usage_conf() -> dict[str, Any]:
    return cast(dict[str, Any], settings.SANDCORP_KIT["USAGE"])


def _prices(**changes: object) -> override_settings:
    kit = dict(settings.SANDCORP_KIT)
    usage = cast(dict[str, object], kit["USAGE"])
    kit["USAGE"] = {**usage, "PRICES": {**cast(dict[str, object], usage["PRICES"]), **changes}}
    return override_settings(SANDCORP_KIT=kit)


def test_usage_round_from_first_call_to_price_recompute(world: World, fake: FakeProvider) -> None:
    system = Principal(iss="kit", sub="sys", kind="system", via="job", tenant_id=world.hanbit.pk)
    with use_clock(FixedClock(NOON)):
        # ① 요약 한 번 + 단가표에 없는 모델 한 번 — 용도·모델·날짜별 합과 단가 없는 호출 수
        assert world.teacher.post("/dashboard/summary", headers=HANBIT).status_code == 303
        with with_tenant(world.hanbit):
            service.record(
                system,
                call_type="chat",
                provider="fake",
                model="not-in-the-price-table",
                usage=Usage(input=100, output=50),
            )
        got = _summary(world.director)
        total = cast(dict[str, object], got["total"])
        assert (total["requests"], total["unpriced_requests"], total["incomplete"]) == (2, 1, False)
        groups = cast(list[dict[str, dict[str, str]]], got["groups"])
        assert {(g["key"]["call_type"], g["key"]["model"], g["key"]["date"]) for g in groups} == {
            ("ai.summary.daily", "fake:demo-small", "2026-03-10"),
            ("chat", "fake:not-in-the-price-table", "2026-03-10"),
        }

        # ② 방문자 분당 3 — 넷째는 429, 다른 방문자·다른 학원은 통과
        assert [_chat(world.teacher, HANBIT, "v1")[0] for _ in range(3)] == [200, 200, 200]
        status, retry_after = _chat(world.teacher, HANBIT, "v1")
        assert (status, retry_after) == (429, "60")
        assert _chat(world.teacher, HANBIT, "v2")[0] == 200
        assert _chat(world.daon_teacher, DAON, "v1")[0] == 200
        assert [_chat(world.daon_teacher, DAON, "v1")[0] for _ in range(2)] == [200, 200]
        assert _chat(world.daon_teacher, DAON, "v1")[0] == 429

        # ③ 원장이 한빛의 값만 올림 — 한빛만 통과, 다온은 그대로 429, 감사 한 행, AI 는 쓰지 못함
        assert _put(world.director, "chat.visitor.minute", 5) == 200
        assert [_chat(world.teacher, HANBIT, "v1")[0] for _ in range(3)] == [200, 200, 429]
        assert _chat(world.daon_teacher, DAON, "v1")[0] == 429
        ai = Principal(
            iss="kit",
            sub="ai-agent",
            kind="ai",
            via="ai",
            tenant_id=world.hanbit.pk,
            scopes=frozenset({"usage.*"}),
        )
        with with_tenant(world.hanbit), pytest.raises(NotPermitted):
            limits.set_limit(ai, "chat.visitor.minute", limit=999, reason="스스로 풀기")
        changed = AuditEvent.objects.filter(action="usage.limit.changed")
        [audit] = changed.filter(tenant=world.hanbit)
        assert audit.changes["limit"] == [3, 5]
        assert not changed.filter(tenant=world.daon).exists()

        # ④ 월 비용 한도 직전 — 요약은 제공자를 부르지 않고 budget_exceeded + 429
        month = world.director.get("/kit/ai/budget", headers=HANBIT).json()
        spent = int(D(month["spent_usd"]) * 1_000_000)
        assert spent > 0
        assert _put(world.director, "ai.monthly.cost", spent + 1) == 200
        called = len(fake.requests)
        blocked = world.teacher.post("/api/dashboard/summary", headers=HANBIT)
        assert (blocked.status_code, blocked.json()["error"]) == (429, "ai_budget_exceeded")
        assert len(fake.requests) == called
        with with_tenant(world.hanbit):
            statuses = AiRun.objects.values_list("status", flat=True)
            assert sorted(statuses) == ["budget_exceeded", "ok"]  # 얼린 시계라 순서는 없다

        # ⑤ 정산이 오지 않는 호출 — 만료 작업이 예약액으로 확정, AiRun 은 error
        assert _put(world.director, "ai.monthly.cost", 1_000_000) == 200

        def dies(request: LlmRequest) -> LlmResponse:
            raise SystemExit  # 호출 중 프로세스가 죽는다

        fake.script(dies)
        with pytest.raises(SystemExit):
            world.teacher.post("/api/dashboard/summary", headers=HANBIT)
        with with_tenant(world.hanbit):
            lost = AiRun.objects.get(status="pending")
            held = UsageCounter.objects.get(rule_key="ai.monthly.cost")
            assert held.reserved > 0

    with use_clock(FixedClock(NOON + timedelta(minutes=16))):
        expired = StringIO()
        call_command("kit_usage", "expire", "--tenant", "hanbit", stdout=expired)
        assert expired.getvalue().splitlines() == [
            "hanbit expired=1 skipped=0 failed=0 mismatches=0"
        ]
        with with_tenant(world.hanbit):
            lost.refresh_from_db()
            confirmed = UsageCounter.objects.get(rule_key="ai.monthly.cost")
            assert (lost.status, confirmed.reserved) == ("error", 0)
            assert lost.cost_usd > 0
        estimated = cast(dict[str, str], _summary(world.director)["total"])
        assert D(estimated["estimated_cost_usd"]) > 0

    # ⑥ 가격 대조는 표를 건드리지 않고, 다시 계산은 dry-run 이 쓰기 0, --apply 가 비용만 바꾼다
    with use_clock(FixedClock(NOON)):
        remote = {"fake:demo-small": Price(D(6), D(30), D("0.6"))}  # 단가가 두 배가 됐다
        table = copy.deepcopy(_usage_conf()["PRICES"])
        out = StringIO()
        with price_source.override({"litellm": FakePriceSource(prices=remote)}):
            call_command("kit_usage", "prices-diff", stdout=out)
        assert "different fake:demo-small ours=3/15/0.3 remote=6/30/0.6" in out.getvalue()
        assert _usage_conf()["PRICES"] == table  # 대조는 표를 고치지 않는다

        doubled = {"fake:demo-small": {"input": "6", "output": "30", "cached": "0.6"}}
        with _prices(**doubled), with_tenant(world.hanbit):
            before = list(UsageBucket.objects.order_by("pk").values_list())
            args = ("kit_usage", "recompute", "--from", "2026-03-10", "--to", "2026-03-10")
            dry = StringIO()
            call_command(*args, "--tenant", "hanbit", stdout=dry)
            assert list(UsageBucket.objects.order_by("pk").values_list()) == before
            assert "dry-run" in dry.getvalue()
            call_command(*args, "--tenant", "hanbit", "--apply", stdout=StringIO())
            after = {b.call_type: b for b in UsageBucket.objects.all()}
        small = after["ai.summary.daily"]
        assert small.cost_usd > 0 and small.requests == 2
