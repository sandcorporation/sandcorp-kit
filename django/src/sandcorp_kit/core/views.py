from datetime import timedelta
from functools import cache

from django.db import DatabaseError, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Max
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_safe

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import ops_log
from sandcorp_kit.core.models import GLOBAL_SCOPE, OpsSettings, Outbox, WorkerHeartbeat
from sandcorp_kit.core.readiness import readiness_checks

HEARTBEAT_WITHIN = timedelta(seconds=90)


@require_safe
def healthz(request: HttpRequest) -> JsonResponse:
    """프로세스가 요청을 받는지만 알린다. DB 등 바깥 상태는 보지 않는다."""
    return JsonResponse({"status": "ok"})


def outbox_max_lag() -> timedelta:
    """이보다 오래 밀린 `pending` 행이 있으면 적체(`SANDCORP_KIT["OUTBOX_MAX_LAG"]`, 초)."""
    return timedelta(seconds=float(str(kit_settings().get("OUTBOX_MAX_LAG", 600))))


@cache
def _kit_core_leaves() -> frozenset[str]:
    """디스크의 `kit_core` 마지막 마이그레이션 이름(프로세스 수명 동안 같다)."""
    loader = MigrationLoader(None, ignore_no_migrations=True)
    return frozenset(name for app, name in loader.graph.leaf_nodes() if app == "kit_core")


def ops_ready() -> str:
    """운영 설정 준비 — `kit_core` 마이그레이션 다 적용·전역 행 있음이면 `ok`.

    아니면 `not_migrated`.
    """
    try:
        with transaction.atomic():  # 표가 없을 때의 오류가 바깥 트랜잭션을 깨지 않게
            applied = MigrationRecorder.Migration.objects.filter(
                app="kit_core", name__in=_kit_core_leaves()
            ).count() == len(_kit_core_leaves())
            ready = applied and OpsSettings.objects.filter(scope_key=GLOBAL_SCOPE).exists()
    except DatabaseError:  # 표가 없다 — 마이그레이션 전
        ready = False
    return "ok" if ready else "not_migrated"


@require_safe
def readyz(request: HttpRequest) -> JsonResponse:
    """DB·Outbox 적체·워커 박동(90초 이내)·운영 설정 준비. 하나라도 나쁘면 503."""
    checks: dict[str, str] = {}
    at = now()
    try:  # 첫 질의가 DB 확인을 겸한다
        late = Outbox.objects.filter(
            status=Outbox.Status.PENDING, due_at__lt=at - outbox_max_lag()
        ).count()
        checks["db"] = "ok"
    except Exception:  # DB 가 어떤 식으로 죽었든 준비 안 됨으로 답한다
        checks["db"] = "down"
        return JsonResponse({"status": "unavailable", "checks": checks}, status=503)
    checks["outbox"] = "ok" if late == 0 else f"backlog:{late}"
    last = WorkerHeartbeat.objects.aggregate(last=Max("at"))["last"]
    checks["worker"] = "ok" if last is not None and at - last <= HEARTBEAT_WITHIN else "stale"
    checks["ops"] = ops_ready()
    for name, check in readiness_checks().items():
        try:
            checks[name] = check()
        except Exception:  # 검사가 죽으면 준비 안 됨 — 까닭은 로그에만(응답에 싣지 않는다)
            ops_log.exception("준비 검사 %s 실패", name)
            checks[name] = "error"
    ok = all(v == "ok" for v in checks.values())
    return JsonResponse(
        {"status": "ok" if ok else "unavailable", "checks": checks}, status=200 if ok else 503
    )
