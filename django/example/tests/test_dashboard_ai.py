"""데모 시나리오 — 대시보드 「요약 만들기」 버튼 → `summary.daily`(fake 제공자) → 화면에 AI 요약.

원장·강사 모두 오늘 현황을 보고 요약을 만들 수 있다(`booking.read`). 실행 기록(`/kit/ai/runs`)과
이번 달 예산(`/kit/ai/budget`)은 `ai.read`(원장)만. 한도를 넘으면 제공자를 부르지 않고 429.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest
from booking.models import Booking, Course, Student
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import AnthropicProvider, FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.usage.models import UsageReservation
from tests.fake_http import FakeHttp
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00


@dataclass
class World:
    hanbit: Tenant
    director: Client
    teacher: Client


@dataclass
class Rows:
    """모듈에서 한 번 만드는 DB 행(`shared_rows.py`) — 시계·로그인 `Client` 는 시험마다 만든다."""

    hanbit: Tenant
    director: Membership
    teacher: Membership


def _build_world() -> Rows:
    with use_clock(FixedClock(NOON)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        director = member(hanbit, "director", "admin")
        teacher = member(hanbit, "teacher", "staff")
        with with_tenant(hanbit):
            math = Course.objects.create(name="수학 1반")
            kim = Student.objects.create(name="김하나", phone="01000000001")
            lee = Student.objects.create(name="이두리", phone="01000000002")
            Booking.objects.create(course=math, student=kim, starts_at=NOON, status="confirmed")
            Booking.objects.create(course=math, student=lee, starts_at=NOON, status="cancelled")
            Booking.objects.create(course=math, student=lee, starts_at=NOON)
        return Rows(hanbit, director, teacher)


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    with use_clock(FixedClock(NOON)):
        yield World(rows.hanbit, login(rows.director), login(rows.teacher))


world = shared_fixture(_build_world, _enter_world, name="world")


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    value = FakeProvider()
    with llm_provider.override({"fake": value}):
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
        "2026-03-10 수업 예약 현황\n- 이 날 수업 3건: 요청 1, 확정 1, 취소 1\n"
        "- 날짜 상관없이 확정 대기 1건, 수강생 2명"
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
    assert (month["month"], month["limit_usd"]) == ("2026-03", "1.000000")  # 데모는 USD 1
    assert month["spent_usd"] == run["cost_usd"] and month["reserved_usd"] == "0.000000"
    assert float(month["spent_usd"]) > 0
    # 원화 칸은 표시 환율(`USAGE["DISPLAY_KRW_PER_USD"]`)이 있을 때만 — 저장·한도는 USD
    assert (month["limit_krw"], month["reserved_krw"]) == ("1400", "0")
    assert run["cost_krw"] == month["spent_krw"]


def test_over_budget_shows_error_without_call(world: World, fake: FakeProvider) -> None:
    usage: dict[str, object] = {
        **cast(dict[str, object], settings.SANDCORP_KIT["USAGE"]),
        "RULES": [{"key": "ai.monthly.cost", "limit": 0}],
    }
    kit = {**settings.SANDCORP_KIT, "USAGE": usage}
    with use_clock(FixedClock(NOON)), override_settings(SANDCORP_KIT=kit):
        page = world.director.post("/dashboard/summary", headers=HANBIT)
        api = world.director.post("/api/dashboard/summary", headers=HANBIT)
    assert page.status_code == 429
    assert b'data-error="ai_budget_exceeded"' in page.content
    assert fake.requests == []  # 제공자 호출 0
    assert api.status_code == 429 and int(api["Retry-After"]) > 0  # 월 끝까지
    assert api.json()["error"] == "ai_budget_exceeded"
    with with_tenant(world.hanbit):
        rows = list(AiRun.objects.all())
    assert [(r.status, r.error_code, r.usage_reservation_id) for r in rows] == [
        ("budget_exceeded", "usage_limit:ai.monthly.cost", None)
    ] * 2


def test_anonymous_cannot_press(world: World, fake: FakeProvider) -> None:
    anonymous = Client()
    assert anonymous.post("/dashboard/summary", headers=HANBIT).status_code in (401, 403)
    assert fake.requests == []


def test_reply_lost_is_not_retried_elsewhere(world: World) -> None:
    """C10 — 실 제공자에 요청이 나간 뒤 응답을 잃으면 과금됐을 수 있다. 다음 경로로 다시 묻지
    않고(1 호출) 예약액으로 한 번 정산, `provider_uncertain` 으로 남기고 503."""
    ai = cast(dict[str, dict[str, object]], settings.SANDCORP_KIT["AI"])
    usage = cast(dict[str, dict[str, object]], settings.SANDCORP_KIT["USAGE"])
    kit = {
        **settings.SANDCORP_KIT,
        "AI": {
            **ai,
            "ROUTES": {
                **ai["ROUTES"],
                "summary.daily": ["anthropic:demo-remote", "fake:demo-backup"],
            },
        },
        "USAGE": {
            **usage,
            "PRICES": {**usage["PRICES"], "anthropic:demo-remote": {"input": 3, "output": 15}},
        },
        "ADAPTERS": accounts("ai.provider", {"anthropic": {"API_KEY": "k-demo"}}),
    }
    http = FakeHttp(["body"]).serve("https://api.anthropic.com/v1/messages")
    backup = FakeProvider()
    with override_settings(SANDCORP_KIT=kit), use_clock(FixedClock(NOON)):
        remote = llm_provider.resolve("anthropic")
        assert isinstance(remote, AnthropicProvider)
        remote.transport = AnthropicProvider.transmitter(remote.options, network=http.network)
        with llm_provider.override({"anthropic": remote}), llm_provider.override({"fake": backup}):
            response = world.teacher.post("/api/dashboard/summary", headers=HANBIT)
    assert (response.status_code, response.json()["error"]) == (503, "ai_unavailable")
    assert (len(http.requests), backup.requests) == (1, [])
    with with_tenant(world.hanbit):
        run = AiRun.objects.get()
    assert (run.provider, run.status, run.error_code) == (
        "anthropic",
        "error",
        "provider_uncertain",
    )
    with with_tenant(world.hanbit):
        reserved = UsageReservation.objects.get(pk=str(run.usage_reservation_id))
    assert run.cost_usd == Decimal(reserved.amounts["cost_usd"]) > 0  # 예약액으로 확정
    assert reserved.status == "settled"


def test_demo_mode_refuses_remote_route(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """공개 데모(`DEMO_MODE`)에서 경로가 원격 제공자면 요청 입구가 막는다 — 500, 제공자 생성·
    실행 기록·네트워크 0(계정이 있어도)."""
    made: list[str] = []
    original = AnthropicProvider.__init__

    def counted(self: AnthropicProvider, *args: object, **kwargs: object) -> None:
        made.append("anthropic")
        original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(AnthropicProvider, "__init__", counted)
    ai = cast(dict[str, dict[str, object]], settings.SANDCORP_KIT["AI"])
    usage = cast(dict[str, dict[str, object]], settings.SANDCORP_KIT["USAGE"])
    kit = {
        **settings.SANDCORP_KIT,
        "DEMO_MODE": True,
        "AI": {**ai, "ROUTES": {**ai["ROUTES"], "summary.daily": ["anthropic:demo-remote"]}},
        "USAGE": {
            **usage,
            "PRICES": {**usage["PRICES"], "anthropic:demo-remote": {"input": 3, "output": 15}},
        },
        "ADAPTERS": accounts("ai.provider", {"anthropic": {"API_KEY": "k-demo"}}),
    }
    with override_settings(SANDCORP_KIT=kit), use_clock(FixedClock(NOON)):
        teacher = Client(raise_request_exception=False)
        teacher.cookies = world.teacher.cookies
        response = teacher.post("/api/dashboard/summary", headers=HANBIT)
    assert (response.status_code, response.json()["error"]) == (500, "internal_error")
    assert made == []
    with with_tenant(world.hanbit):
        assert AiRun.objects.count() == 0
