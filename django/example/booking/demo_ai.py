"""데모용 가짜 AI — 외부 없이 흔한 검색 문장을 목록 조건으로 바꾸고, 요약은 줄을 살려 돌려준다.

키트의 `FakeProvider` 는 입력을 되돌리기만 해서(검색 문장이 그대로 `{"summary": …}` 로 나온다)
화면에서 「이번 주 취소된 예약」이 아무 조건도 못 만들었다. 데모 앱은 `fake` 이름표를 이 클래스로
바꿔 묶는다(`booking.apps`) — 시험이 `llm_provider.override` 로 넣는 `FakeProvider` 가 먼저다.
"""

from __future__ import annotations

import json
import re
from calendar import monthrange
from datetime import date, timedelta

from django.utils import timezone

from sandcorp_kit.ai.llm import JSON, LlmRequest, LlmResponse, Usage
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.effects import guard_effect

# 한 칸이라도 겹치면 안 되는 순서다 — 「확정 대기」·「확정 안 된」을 「확정」보다 먼저 본다.
_STATUS = (
    (
        "requested",
        re.compile(r"확정\s*(대기|전|안|되지|않)|미확정|대기|신청|요청|미납|미결제|결제\s*(안|전)"),
    ),
    ("cancelled", re.compile(r"취소")),
    ("expired", re.compile(r"만료")),
    ("confirmed", re.compile(r"확정")),
)
# 예약 검색 프롬프트의 출력 스키마가 가진 칸 — 이것으로 검색 요청을 안다
_SEARCH_KEY = "starts_at__gte"


def interpret(text: str, today: date) -> dict[str, str]:
    """검색 문장 → 목록 조건(`status`·`starts_at__gte`·`starts_at__lte`). 못 읽으면 빈 사전.

    날짜는 `YYYY-MM-DD`(시작)·`YYYY-MM-DDT23:59:59`(끝) — 화면의 기간 칸과 같은 모양이다.
    """
    found: dict[str, str] = {}
    for status, pattern in _STATUS:
        if pattern.search(text):
            found["status"] = status
            break
    span = _span(text, today)
    if span is not None:
        found["starts_at__gte"] = span[0].isoformat()
        found["starts_at__lte"] = f"{span[1].isoformat()}T23:59:59"
    return found


def _span(text: str, today: date) -> tuple[date, date] | None:
    compact = re.sub(r"\s+", "", text)
    monday = today - timedelta(days=today.weekday())
    if "다음주" in compact:
        start = monday + timedelta(days=7)
        return start, start + timedelta(days=6)
    if "지난주" in compact:
        start = monday - timedelta(days=7)
        return start, start + timedelta(days=6)
    if "이번주" in compact or "금주" in compact:
        return monday, monday + timedelta(days=6)
    if "이번달" in compact or "이달" in compact:
        return today.replace(day=1), today.replace(day=monthrange(today.year, today.month)[1])
    for word, offset in (("그저께", -2), ("어제", -1), ("오늘", 0), ("내일", 1), ("모레", 2)):
        if word in compact:
            day = today + timedelta(days=offset)
            return day, day
    return None


class DemoFakeProvider(FakeProvider):
    """정한 답(`script`)이 없을 때: 검색 요청은 `interpret`, 목록(`- `)이 든 입력은 줄을 살려,
    그 밖은 키트 `FakeProvider` 그대로(줄을 「 · 」로 이은 짧은 되돌림)."""

    def complete(self, request: LlmRequest) -> LlmResponse:
        if self.steps:
            return super().complete(request)
        schema = request.response_schema
        properties = schema.get("properties") if isinstance(schema, dict) else None
        last = request.messages[-1].content if request.messages else ""
        if isinstance(properties, dict) and _SEARCH_KEY in properties:
            answer = interpret(last, timezone.localtime(now()).date())
            parsed: JSON = {**answer}
            return self._answer(request, json.dumps(answer, ensure_ascii=False), parsed)
        lines = [" ".join(line.split()) for line in last.splitlines()]
        if schema is None and any(line.startswith("- ") for line in lines):
            return self._answer(request, "\n".join(line for line in lines if line), None)
        return super().complete(request)

    def _answer(self, request: LlmRequest, text: str, parsed: JSON) -> LlmResponse:
        guard_effect("제공자 complete")
        self.requests.append(request)
        text = text[: request.max_tokens]
        usage = Usage(input=len(request.system) + len(text), output=len(text))
        return LlmResponse(text, usage, request.model, 0, parsed, (), False)
