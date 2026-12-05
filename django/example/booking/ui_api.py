"""관리자 UI 가 쓰는 데모 JSON(spec/modules/ai.md 「데모」 — 대시보드·자연어 검색·다음 행동).

화면은 여기서 준 필드만 그린다. 스코프가 없는 사람에게는 그 칸을 싣지 않는다
(클라이언트에서 가리지 않는다).
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta

from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from booking import dashboard
from booking.lists import BOOKINGS
from booking.models import READ_BOOKING, REMIND_BOOKING, Booking, Student
from sandcorp_kit.ai import queue, service
from sandcorp_kit.ai.models import AiRun, Proposal, RuleRun
from sandcorp_kit.ai.serialize import proposal_json
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.perm.check import check, current_principal, require, require_scope

SEARCH_PURPOSE = "search.booking"
REMIND_PURPOSE = "remind.unpaid"
REMIND_ACTION = "booking.remind_unpaid"
# 자연어 검색 결과로 받는 목록 인자 — 목록 정의(`BOOKINGS`)가 다시 검사한다.
SEARCH_KEYS = ("status", "course__name", "starts_at__gte", "starts_at__lte")


def _json(data: object, status: int = 200) -> JsonResponse:
    return JsonResponse(data, status=status, safe=False, json_dumps_params={"ensure_ascii": False})


def _body(request: HttpRequest) -> dict[str, object]:
    try:
        body = json.loads(request.body or b"{}")
    except ValueError as error:
        raise InvalidArgs("JSON 본문이 필요하다") from error
    if not isinstance(body, dict):
        raise InvalidArgs("JSON 객체가 필요하다")
    return body


def _summary(day: str) -> dict[str, object] | None:
    latest = (
        AiRun.objects.filter(
            purpose=dashboard.PURPOSE, input_ref=f"dashboard:{day}", status=AiRun.Status.OK
        )
        .order_by("-created_at", "-id")
        .first()
    )
    if latest is None:
        return None
    text = latest.output.get("text", "") if isinstance(latest.output, dict) else ""
    return {"text": str(text), "ai_run": str(latest.pk), "created_at": latest.created_at}


def _tasks(principal: Principal) -> list[dict[str, object]]:
    """할 일 — 볼 수 있는 것만 싣는다."""
    tasks: list[dict[str, object]] = []
    requested = Booking.objects.filter(status=Booking.Status.REQUESTED).count()
    if requested:
        tasks.append(
            {
                "key": "bookings.requested",
                "label": f"확정 대기 예약 {requested}건",
                "tone": "warn",
                "href": "/bookings?status=requested",
            }
        )
    if check(principal, "ai.approve"):
        pending = Proposal.objects.filter(status=Proposal.Status.PENDING).count()
        if pending:
            tasks.append(
                {
                    "key": "ai.pending",
                    "label": f"AI 초안 승인 대기 {pending}건",
                    "tone": "warn",
                    "href": "/automation",
                }
            )
    if check(principal, "ai.read"):
        failed = RuleRun.objects.filter(
            status=RuleRun.Status.FAILED, created_at__gte=now() - timedelta(days=7)
        ).count()
        if failed:
            tasks.append(
                {
                    "key": "ai.failed",
                    "label": f"자동화 실패 {failed}건",
                    "tone": "bad",
                    "href": "/automation",
                }
            )
    return tasks


@require_GET
@require_scope(READ_BOOKING)
def dashboard_json(request: HttpRequest) -> JsonResponse:
    """`GET /api/dashboard` — 이번 달(서울) 숫자 넷·날짜별 예약 추이·할 일·오늘 AI 요약."""
    principal = current_principal(request)
    today = timezone.localtime(now()).date()
    first = today.replace(day=1)
    start = timezone.make_aware(datetime.combine(first, time.min))
    following = (first + timedelta(days=32)).replace(day=1)
    end = timezone.make_aware(datetime.combine(following, time.min))
    month = Booking.objects.filter(starts_at__gte=start, starts_at__lt=end)
    live = month.exclude(status__in=[Booking.Status.CANCELLED, Booking.Status.EXPIRED])
    per_day: dict[str, int] = {}
    for at in live.values_list("starts_at", flat=True):
        key = timezone.localtime(at).date().isoformat()
        per_day[key] = per_day.get(key, 0) + 1
    trend = []
    day = first
    while day <= today and day < end.date():
        trend.append({"date": day.isoformat(), "value": per_day.get(day.isoformat(), 0)})
        day += timedelta(days=1)
    label = f"{first.month}월"
    stats = [
        {"key": "month", "label": f"{label} 예약", "value": live.count(), "unit": "건"},
        {
            "key": "requested",
            "label": "확정 대기",
            "value": Booking.objects.filter(status=Booking.Status.REQUESTED).count(),
            "unit": "건",
        },
        {
            "key": "cancelled",
            "label": f"{label} 취소",
            "value": month.filter(status=Booking.Status.CANCELLED).count(),
            "unit": "건",
        },
        {"key": "students", "label": "수강생", "value": Student.objects.count(), "unit": "명"},
    ]
    return _json(
        {
            "date": today.isoformat(),
            "stats": stats,
            "trend": trend,
            "tasks": _tasks(principal),
            "summary": _summary(today.isoformat()),
        }
    )


@require_POST
@require_scope(READ_BOOKING)
def dashboard_summary_json(request: HttpRequest) -> JsonResponse:
    """`POST /api/dashboard/summary` — 오늘 요약을 만든다(fake). 한도 초과는 429 오류 형식."""
    counts = dashboard.today_counts()
    run = service.raise_for(
        service.run(
            current_principal(request),
            dashboard.PURPOSE,
            variables=counts,
            input_ref=f"dashboard:{counts['date']}",
        )
    )
    text = run.output.get("text", "") if isinstance(run.output, dict) else ""
    return _json({"text": str(text), "ai_run": str(run.pk), "created_at": run.created_at}, 201)


@require_POST
@require_scope(READ_BOOKING)
def booking_search(request: HttpRequest) -> JsonResponse:
    """`POST /api/bookings/search {text}` — 자연어 → 목록 인자(`q`·`filter`).

    AI 가 준 값 중 `SEARCH_KEYS` 이고 읽을 수 있는 필터만 싣는다. 하나도 없으면 `q = text`.
    """
    principal = current_principal(request)
    text = _body(request).get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 200:
        raise InvalidArgs("검색어가 필요하다", fields={"text": ["invalid"]})
    run = service.raise_for(
        service.run(principal, SEARCH_PURPOSE, variables={"text": text.strip()}, input_ref="search")
    )
    answer = run.output.get("json") if isinstance(run.output, dict) else None
    found = answer if isinstance(answer, dict) else {}
    filters: dict[str, str] = {}
    for key in SEARCH_KEYS:
        value = found.get(key)
        path = key.split("__")[0] if key.startswith("starts_at") else key
        if isinstance(value, str) and value and BOOKINGS.readable(path, principal.scopes):
            filters[key] = value
    query: dict[str, object] = {"filter": filters} if filters else {"q": text.strip()}
    return _json({"query": query, "ai_run": str(run.pk)})


def _next_actions(principal: Principal, booking: Booking) -> list[dict[str, str]]:
    if booking.status != Booking.Status.REQUESTED:
        return []
    if not check(principal, REMIND_BOOKING, booking):
        return []
    open_ = Proposal.objects.filter(
        action_key=REMIND_ACTION,
        status=Proposal.Status.PENDING,
        target_type=Booking._meta.label_lower,
        target_id=str(booking.pk),
    ).exists()
    if open_:
        return []
    return [
        {
            "key": "remind_unpaid",
            "label": "미납 안내 메일 초안",
            "reason": "신청 뒤 확정(결제)이 없다",
        }
    ]


def _find(principal: Principal, booking_id: int) -> Booking:
    require(principal, READ_BOOKING)
    try:
        return get_scoped(Booking, booking_id)
    except Booking.DoesNotExist as error:
        raise NotFound("예약이 없다") from error


@require_GET
def booking_next(request: HttpRequest, booking_id: int) -> JsonResponse:
    """`GET /api/bookings/{id}/next` — AI 다음 행동 후보(만들 수 있는 사람에게만)."""
    principal = current_principal(request)
    return _json({"data": _next_actions(principal, _find(principal, booking_id))})


@require_POST
def booking_next_propose(request: HttpRequest, booking_id: int, key: str) -> JsonResponse:
    """`POST /api/bookings/{id}/next/{key}` — 초안을 만들어 승인 큐에 올린다(201 제안)."""
    principal = current_principal(request)
    booking = _find(principal, booking_id)
    require(principal, REMIND_BOOKING, booking)
    if key not in {a["key"] for a in _next_actions(principal, booking)}:
        raise NotFound("할 수 있는 다음 행동이 아니다")
    run = service.raise_for(
        service.run(
            principal,
            REMIND_PURPOSE,
            variables={"student": booking.student.name, "course": booking.course.name},
            input_ref=f"booking:{booking.pk}",
        )
    )
    text = run.output.get("text", "") if isinstance(run.output, dict) else ""
    proposal = queue.propose(
        principal,
        REMIND_ACTION,
        payload={"booking": booking.pk, "body": str(text)},
        ai_run=run,
        reason="신청 뒤 확정(결제)이 없다",
    )
    return _json(proposal_json(proposal), 201)
