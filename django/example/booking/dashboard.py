"""데모 대시보드 — 오늘 예약 현황과 AI 요약(`summary.daily`, fake 제공자) 버튼."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from booking.models import READ_BOOKING, Booking, Student
from sandcorp_kit.ai import service
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.perm.check import current_principal, require_scope

PURPOSE = "summary.daily"


def today_counts(day: date | None = None) -> dict[str, str | int]:
    """그날(기본 오늘) 수업 예약 현황 — 요약 프롬프트 변수, 규칙 「일일 요약」 이벤트 필드."""
    day = day or timezone.localtime(now()).date()
    start = timezone.make_aware(datetime.combine(day, time.min))
    today = Booking.objects.filter(starts_at__gte=start, starts_at__lt=start + timedelta(days=1))
    by = {status: today.filter(status=status).count() for status in Booking.Status.values}
    return {
        "date": day.isoformat(),
        "total": sum(by.values()),
        "requested": by.get(Booking.Status.REQUESTED, 0),
        "confirmed": by.get("confirmed", 0),
        "cancelled": by.get("cancelled", 0),
        # 대시보드 「확정 대기」 타일과 같은 기준(날짜 상관없이 전체) — 요약에 같은 숫자를 둔다.
        "pending": Booking.objects.filter(status=Booking.Status.REQUESTED).count(),
        "students": Student.objects.count(),
    }


def _page(request: HttpRequest, error: KitError | None = None) -> HttpResponse:
    counts = today_counts()
    latest = (
        AiRun.objects.filter(purpose=PURPOSE, input_ref=f"dashboard:{counts['date']}")
        .order_by("-created_at", "-id")
        .first()
    )
    return render(
        request,
        "booking/dashboard.html",
        {"counts": counts, "latest": latest, "error": error},
        status=200 if error is None else error.status,
    )


@require_GET
@require_scope(READ_BOOKING)
def dashboard(request: HttpRequest) -> HttpResponse:
    return _page(request)


@require_POST
@require_scope(READ_BOOKING)
def dashboard_summary(request: HttpRequest) -> HttpResponse:
    counts = today_counts()
    run = service.run(
        current_principal(request),
        PURPOSE,
        variables=counts,
        input_ref=f"dashboard:{counts['date']}",
    )
    try:
        service.raise_for(run)
    except KitError as error:
        return _page(request, error)
    return HttpResponseRedirect(reverse("dashboard"), status=303)
