"""데모 시나리오 — 대시보드 「요약 만들기」 버튼 → `summary.daily`(fake 제공자) → 화면에 AI 요약.

원장·강사 모두 오늘 현황을 보고 요약을 만들 수 있다(`booking.read`). 실행 기록(`/kit/ai/runs`)과
이번 달 예산(`/kit/ai/budget`)은 `ai.read`(원장)만. 한도를 넘으면 제공자를 부르지 않고 429.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import FakeProvider, use_provider
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.people import login, member

HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00


@dataclass
class World:
    hanbit: Tenant
    director: Client
    teacher: Client


@pytest.fixture
def world(db: None) -> Iterator[World]:
    with use_clock(FixedClock(NOON)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        director = login(member(hanbit, "director", "admin"))
        teacher = login(member(hanbit, "teacher", "staff"))
        with with_tenant(hanbit):
            math = Course.objects.create(name="수학 1반")
            kim = Student.objects.create(name="김하나", phone="01000000001")
            lee = Student.objects.create(name="이두리", phone="01000000002")
            Booking.objects.create(course=math, student=kim, starts_at=NOON, status="confirmed")
            Booking.objects.create(course=math, student=lee, starts_at=NOON, status="cancelled")
            Booking.objects.create(course=math, student=lee, starts_at=NOON)
        yield World(hanbit, director, teacher)


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    with use_provider("fake", FakeProvider()) as value:
        yield value


def test_button_makes_summary(world: World, fake: FakeProvider) -> None:
    with use_clock(FixedClock(NOON)):
        page = world.teacher.get("/dashboard", headers=HANBIT)
        assert page.status_code == 200
        assert b'data-count="total">3<' in page.content
        assert b"data-ai-draft" not in page.content
        done = world.teacher.post("/dashboard/summary", headers=HANBIT)
        assert done.status_code == 303 and done["Location"] == "/dashboard"
        page = world.teacher.get("/dashboard", headers=HANBIT)
    assert fake.requests[0].messages[0].content == (
        "2026-03-10 수업 예약 현황\n- 전체 3건: 요청 1, 확정 1, 취소 1\n- 수강생 2명"
    )
    with with_tenant(world.hanbit):
        run = AiRun.objects.get()
    assert (run.status, run.purpose, run.input_ref) == (
        "ok",
        "summary.daily",
        "dashboard:2026-03-10",
    )
    assert run.output is not None
    assert f'data-run="{run.pk}"'.encode() in page.content
    assert run.output["text"].encode() in page.content


def test_runs_and_budget_need_ai_read(world: World, fake: FakeProvider) -> None:
    with use_clock(FixedClock(NOON)):
        world.teacher.post("/dashboard/summary", headers=HANBIT)
        assert world.teacher.get("/kit/ai/runs", headers=HANBIT).status_code == 403
        runs = world.director.get("/kit/ai/runs?purpose=summary.daily", headers=HANBIT).json()
        month = world.director.get("/kit/ai/budget", headers=HANBIT).json()
    [run] = runs["data"]
    assert run["prompt_version"] == {"key": "summary.daily", "version": 1}
    assert run["model"] == "demo-small" and run["status"] == "ok"
    assert month["month"] == "2026-03" and month["limit_krw"] == "1000"
    assert month["spent_krw"] == run["cost_krw"] and month["reserved_krw"] == "0.0000"


def test_over_budget_shows_error_without_call(world: World, fake: FakeProvider) -> None:
    ai: dict[str, object] = {
        **cast(dict[str, object], settings.SANDCORP_KIT["AI"]),
        "MONTHLY_LIMIT_KRW": 0,
    }
    kit = {**settings.SANDCORP_KIT, "AI": ai}
    with use_clock(FixedClock(NOON)), override_settings(SANDCORP_KIT=kit):
        page = world.director.post("/dashboard/summary", headers=HANBIT)
    assert page.status_code == 429
    assert b'data-error="ai_budget_exceeded"' in page.content
    assert fake.requests == []


def test_anonymous_cannot_press(world: World, fake: FakeProvider) -> None:
    anonymous = Client()
    assert anonymous.post("/dashboard/summary", headers=HANBIT).status_code in (401, 403)
    assert fake.requests == []
