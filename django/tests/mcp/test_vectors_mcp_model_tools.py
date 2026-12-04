"""`spec/vectors/mcp/2025-11-25/model-tools.json` 실행기 — 데모 `ModelToolset`(예약).

데모가 등록한 `list_bookings`·`get_booking`·`update_booking` 을
키트 발급 토큰(시험 고정 키)으로 부른다.
한 사례 안의 걸음은 DB·시계(초 단위로 맞춘 고정 시계)를 잇는다.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from booking.models import Booking, Course, Student
from django.test import Client
from django.utils.dateparse import parse_datetime

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member
from tests.shared_rows import shared_fixture
from tests.vectors import Case, cases, load

VECTOR = load("mcp/2025-11-25/model-tools.json")
FIXTURES = VECTOR["fixtures"]

pytestmark = pytest.mark.django_db


def _world() -> tuple[dict[str, int], dict[str, str]]:
    """테넌트·멤버·수업·예약을 만들고 (예약 이름 → id, 토큰 이름 → 토큰)."""
    install_test_keys()
    tenants = {
        key: Tenant.objects.create(slug=key, name=name) for key, name in FIXTURES["tenants"].items()
    }
    members = {
        key: member(tenants[spec["tenant"]], key, spec["role"])
        for key, spec in FIXTURES["members"].items()
    }
    courses: dict[str, Course] = {}
    for key, spec in FIXTURES["courses"].items():
        with with_tenant(tenants[spec["tenant"]]):
            teacher = members[spec["instructor"]] if "instructor" in spec else None
            courses[key] = Course.objects.create(name=spec["name"], instructor=teacher)
    ids: dict[str, int] = {}
    for n, (key, spec) in enumerate(FIXTURES["bookings"].items()):
        course = courses[spec["course"]]
        with with_tenant(course.tenant):
            student = Student.objects.create(name=spec["student"], phone=f"010-0000-000{n}")
            starts = parse_datetime(spec["starts_at"]) if spec["starts_at"] else None
            ids[key] = Booking.objects.create(course=course, student=student, starts_at=starts).pk
    app = oauth_client("claude", scopes=("booking.read", "booking.update", "booking.update_any"))
    resource = "https://api.academy.test/mcp"
    tokens = {
        name: kit_token(
            members[spec["member"]].user,
            app,
            tenants["hanbit"],
            scope=spec["scope"],
            resource=resource,
        )
        for name, spec in FIXTURES["tokens"].items()
    }
    return ids, tokens


world = shared_fixture(_world, name="world")


def _resolve(value: Any, ids: dict[str, int], answers: list[dict[str, Any]]) -> Any:  # Any: JSON
    if isinstance(value, dict):
        return {key: _resolve(one, ids, answers) for key, one in value.items()}
    if isinstance(value, list):
        return [_resolve(one, ids, answers) for one in value]
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    kind, _, ref = value[1:].partition(":")
    if kind == "id":
        return ids[ref]
    earlier = answers[int(ref)]
    if kind == "cursor":
        return earlier["next_cursor"]
    if kind == "tamper":
        cursor: str = earlier["next_cursor"]
        return cursor[:-1] + ("A" if cursor[-1] != "A" else "B")
    assert kind == "confirm", value
    return earlier["confirm_token"]


def _subset(expected: Any, actual: Any) -> None:  # Any: JSON
    if isinstance(expected, dict):
        assert isinstance(actual, dict), actual
        for key, one in expected.items():
            assert key in actual, (key, actual)
            _subset(one, actual[key])
    else:
        assert actual == expected, (expected, actual)


@pytest.mark.parametrize("case", cases(VECTOR, {"steps"}))
def test_mcp_model_tools(case: Case, world: tuple[dict[str, int], dict[str, str]]) -> None:
    ids, tokens = world
    names = {pk: key for key, pk in ids.items()}
    claude = Client(headers={"X-Tenant": "hanbit"})
    clock = FixedClock(datetime(2026, 3, 1, tzinfo=UTC))
    answers: list[dict[str, Any]] = []
    with use_clock(clock):
        for step in case["steps"]:
            clock.advance(step.get("advance", 0))
            arguments = _resolve(step["arguments"], ids, answers)
            call = rpc("tools/call", {"name": step["tool"], "arguments": arguments})
            token = tokens[step.get("token", "owner")]
            body = post(claude, call, token=token).json()
            expect = _resolve(step["expect"], ids, answers)
            if expect["error_code"] is not None:
                assert body["error"]["code"] == expect["error_code"], body
                assert body["error"]["data"]["fields"] == expect["fields"], body
                answers.append({})
                continue
            result = body["result"]
            structured: dict[str, Any] = result["structuredContent"]
            answers.append(structured)
            if expect["tool_error"] is not None:
                assert result["isError"] is True, result
                assert structured["error"] == expect["tool_error"], structured
                continue
            assert result["isError"] is False, result
            if expect["ids"] is not None:
                assert [names[row["id"]] for row in structured["items"]] == expect["ids"]
                assert (structured["next_cursor"] is not None) is expect["next"], structured
            if expect["structured"] is not None:
                _subset(expect["structured"], structured)
