"""데모 시나리오 — 학원마다 하루 채팅 한도를 원장이 바꾸고, 사용량을 용도·모델·날짜별로 본다.

- 원장(역할 admin)이 `PUT /kit/usage/limits/chat.tenant.day` 로 한빛의 한도만 올리면 한빛만 더
  통과한다(다온은 그대로 429). 값은 다음 호출부터 적용되고 감사가 한 행 남는다.
- 강사(staff)와 AI 주체는 값을 쓰지 못한다.
- `GET /kit/usage/summary` 는 용도·모델·날짜별 합과 단가 없는 호출 수를 낸다.

외부 호출 없음 — fake.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import limits, service
from sandcorp_kit.usage.models import UsageLimit
from sandcorp_kit.usage.service import Usage
from tests.people import login, member
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
DAON = {"X-Tenant": "daon"}
RULE = "chat.tenant.day"
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00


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


def _config(**changes: object) -> override_settings:
    kit = dict(settings.SANDCORP_KIT)
    kit["USAGE"] = {**cast(dict[str, object], kit["USAGE"]), **changes}
    return override_settings(SANDCORP_KIT=kit)


def _chat(client: Client, headers: dict[str, str], n: int) -> int:
    """채팅 한 번 — 방문자를 호출마다 바꿔 방문자 분당 한도(3)에 걸리지 않게 한다."""
    return client.post("/api/chat", headers={**headers, "X-Visitor-Id": f"visitor-{n}"}).status_code


def _put(client: Client, body: dict[str, object], headers: dict[str, str] = HANBIT) -> int:
    return client.put(
        f"/kit/usage/limits/{RULE}", data=body, content_type="application/json", headers=headers
    ).status_code


def _record(tenant: Tenant, at: datetime, call_type: str, model: str) -> None:
    system = Principal(iss="kit", sub="sys", kind="system", via="job", tenant_id=tenant.pk)
    with use_clock(FixedClock(at)), with_tenant(tenant):
        service.record(
            system,
            call_type=call_type,
            provider="fake",
            model=model,
            usage=Usage(input=100, output=50),
        )


def test_raising_hanbits_limit_lets_only_hanbit_through_from_the_next_call(world: World) -> None:
    with use_clock(FixedClock(NOON)), _config(RULES=[{"key": RULE, "limit": 2}]):
        for tenant_headers, client in ((HANBIT, world.teacher), (DAON, world.daon_teacher)):
            assert [_chat(client, tenant_headers, n) for n in range(3)] == [200, 200, 429]
        assert _put(world.director, {"limit": 4, "reason": "봄 학기 특강"}) == 200
        assert [_chat(world.teacher, HANBIT, n) for n in range(10, 13)] == [200, 200, 429]
        assert _chat(world.daon_teacher, DAON, 20) == 429  # 다온은 그대로
    with with_tenant(world.hanbit):
        [audit] = AuditEvent.objects.filter(action="usage.limit.changed")
        assert UsageLimit.objects.get().limit == 4
    assert audit.changes["limit"] == [2, 4] and audit.meta["reason"] == "봄 학기 특강"
    assert audit.actor_sub != ""  # 쓴 사람이 남는다
    with with_tenant(world.daon):
        assert not UsageLimit.objects.exists()


def test_teacher_and_ai_principals_cannot_write_the_value(world: World) -> None:
    assert (
        _put(world.teacher, {"limit": 999, "reason": "올려 주세요"}) == 403
    )  # staff — 스코프 없음
    ai = Principal(
        iss="kit",
        sub="ai-agent",
        kind="ai",
        via="ai",
        tenant_id=world.hanbit.pk,
        scopes=frozenset({"usage.*"}),
    )
    with with_tenant(world.hanbit):
        with pytest.raises(NotPermitted):
            limits.set_limit(ai, RULE, limit=999, reason="스스로 풀기")
        assert not UsageLimit.objects.exists()
        assert not AuditEvent.objects.filter(action="usage.limit.changed").exists()


def test_limits_list_shows_where_the_value_came_from(world: World) -> None:
    assert _put(world.director, {"limit": 30, "reason": "x"}) == 200
    mine = world.director.get("/kit/usage/limits", headers=HANBIT).json()["data"]
    assert {r["rule"]: (r["limit"], r["source"]) for r in mine}[RULE] == (30, "tenant")
    other = login_of(world.daon).get("/kit/usage/limits", headers=DAON).json()["data"]
    assert {r["rule"]: (r["limit"], r["source"]) for r in other}[RULE] == (20, "default")


def login_of(tenant: Tenant) -> Client:
    return login(member(tenant, f"owner-{tenant.slug}", "admin"))


def test_summary_groups_by_purpose_model_and_date_and_counts_unpriced(world: World) -> None:
    _record(world.hanbit, NOON, "chat", "demo-small")
    _record(world.hanbit, NOON, "summary.daily", "demo-small")
    _record(world.hanbit, NOON + timedelta(days=1), "chat", "not-in-the-price-table")
    _record(world.daon, NOON, "chat", "demo-small")  # 다른 학원 — 보이지 않는다
    got = world.director.get(
        "/kit/usage/summary?group_by=call_type,model,date", headers=HANBIT
    ).json()
    total = got["total"]
    assert (total["requests"], total["unpriced_requests"], total["incomplete"]) == (3, 1, False)
    assert total["cost_krw"] == "3"  # 단가 있는 두 건 0.0021 USD × 1400 = 2.94 → 원 단위 반올림
    rows = {(g["key"]["call_type"], g["key"]["model"], g["key"]["date"]): g for g in got["groups"]}
    assert set(rows) == {
        ("chat", "fake:demo-small", "2026-03-10"),
        ("summary.daily", "fake:demo-small", "2026-03-10"),
        ("chat", "fake:not-in-the-price-table", "2026-03-11"),
    }
    assert rows[("chat", "fake:not-in-the-price-table", "2026-03-11")]["unpriced_requests"] == 1


def test_summary_is_closed_to_a_teacher(world: World) -> None:
    assert world.teacher.get("/kit/usage/summary", headers=HANBIT).status_code == 403
