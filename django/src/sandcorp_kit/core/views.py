from datetime import timedelta

from django.db import connection
from django.db.models import Max
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_safe

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.models import Outbox, WorkerHeartbeat

HEARTBEAT_WITHIN = timedelta(seconds=90)


@require_safe
def healthz(request: HttpRequest) -> JsonResponse:
    """프로세스가 요청을 받는지만 알린다. DB 등 바깥 상태는 보지 않는다."""
    return JsonResponse({"status": "ok"})


def outbox_max_lag() -> timedelta:
    """이보다 오래 밀린 `pending` 행이 있으면 적체(`SANDCORP_KIT["OUTBOX_MAX_LAG"]`, 초)."""
    return timedelta(seconds=float(str(kit_settings().get("OUTBOX_MAX_LAG", 600))))


@require_safe
def readyz(request: HttpRequest) -> JsonResponse:
    """DB·Outbox 적체·워커 박동(90초 이내). 하나라도 나쁘면 503."""
    checks: dict[str, str] = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["db"] = "ok"
    except Exception:  # DB 가 어떤 식으로 죽었든 준비 안 됨으로 답한다
        checks["db"] = "down"
        return JsonResponse({"status": "unavailable", "checks": checks}, status=503)
    at = now()
    late = Outbox.objects.filter(
        status=Outbox.Status.PENDING, due_at__lt=at - outbox_max_lag()
    ).count()
    checks["outbox"] = "ok" if late == 0 else f"backlog:{late}"
    last = WorkerHeartbeat.objects.aggregate(last=Max("at"))["last"]
    checks["worker"] = "ok" if last is not None and at - last <= HEARTBEAT_WITHIN else "stale"
    ok = all(v == "ok" for v in checks.values())
    return JsonResponse(
        {"status": "ok" if ok else "unavailable", "checks": checks}, status=200 if ok else 503
    )
