"""`kit_worker` 종료 신호 시험의 자식 프로세스(`python -m tests.worker_stop_child <모드>`).

실제 프로세스에서 `kit_worker` 를 돌리고, 일이 시작되면 한 줄(`started …`)을 쓴다 — 시험은 그 줄을
받고 SIGTERM 을 보낸다(고정 sleep 없음). 일은 표준 입력 한 줄을 기다린다(실제 막힌 읽기 — 시험이
`go` 를 주면 끝나고 안 주면 끊길 때까지 막힌다). `kit_worker` 가 돌아오면 행 상태와 「다음 워커가
바로 집는 것」을 `RESULT <json>` 한 줄로 쓰고 끝난다.

모드: `idle`(일 없음) · `short`(끝내 주는 일 + 시작 안 한 일) ·
`long`(끊기는 일 + 시작 안 한 일 둘) · `job`(끊기는 예약 작업) ·
`alert`(결과 모름으로 끝난 뒤 알림 수신자가 끝나지 않는다 + 시작 안 한 일) ·
`stubborn`(알림 수신자가 끊김을 삼키고 계속 막힌다 — 포기 상한).
"""

from __future__ import annotations

import json
import os
import sys
from datetime import timedelta

import django
from django.core.management import call_command

from tests.worker_stop_app import LOGS, SENT, _say

# 시험 쪽이 SIGTERM 뒤 도는 일을 끊기까지 기다리는 초(기본 7초를 줄인다 — 시험이 7초 걸리지 않게).
STOP_AFTER = "0.3"
# 알림 상한·놓아주기 상한도 같은 이유로 줄인다(기본 1초씩).
CAP = 0.3


def _snapshot() -> dict[str, object]:
    from django.db.models import Q

    from sandcorp_kit.core import worker
    from sandcorp_kit.core.clock import now
    from sandcorp_kit.core.models import Outbox
    from sandcorp_kit.jobs import runner
    from sandcorp_kit.jobs.models import JobRun

    at = now()

    def lock(value: object) -> str:
        return "none" if value is None else ("past" if value < at else "future")  # type: ignore[operator]

    outbox_rows = {
        r.idempotency_key: {
            "status": r.status,
            "attempts": r.attempts,
            "lookup_first": r.lookup_first,
            "locked": lock(r.locked_until),
        }
        for r in Outbox.objects.all()
    }
    job_rows = [
        {
            "status": r.status,
            "attempts": r.attempts,
            "locked": lock(r.locked_until),
            "started_at": r.started_at is not None,
        }
        for r in JobRun.objects.filter(~Q(status=JobRun.Status.OK))
    ]
    nxt = {
        "outbox": {row.idempotency_key: reclaimed for row, reclaimed in worker.claim("next")},
        "jobs": [(run.attempts, reclaimed) for run, reclaimed in runner.claim("next")],
    }
    return {"outbox": outbox_rows, "jobs": job_rows, "next": nxt, "sent": SENT, "logs": LOGS}


def main(mode: str) -> None:
    django.setup()
    call_command("migrate", verbosity=0)
    from sandcorp_kit.core import outbox
    from sandcorp_kit.core.clock import now
    from sandcorp_kit.core.models import Outbox

    at = now()
    if mode in ("short", "long"):
        outbox.enqueue("stop.work", {}, idempotency_key="a", due_at=at - timedelta(seconds=30))
        outbox.enqueue("stop.work", {}, idempotency_key="b", due_at=at - timedelta(seconds=20))
        if mode == "long":  # 앞 워커가 죽어 임대가 끝난 행 — 앞 시도 결과를 모른다
            outbox.enqueue("stop.work", {}, idempotency_key="c", due_at=at - timedelta(seconds=10))
            Outbox.objects.filter(idempotency_key="c").update(
                status="sending", attempts=1, locked_until=at - timedelta(seconds=5)
            )
    elif mode in ("alert", "stubborn"):
        # a: 앞 워커가 죽어 임대가 끝난 행(재조회 불가 → unknown → 알림) · b: 시작 안 한 행
        outbox.enqueue("stop.work", {}, idempotency_key="a", due_at=at - timedelta(seconds=30))
        outbox.enqueue("stop.work", {}, idempotency_key="b", due_at=at - timedelta(seconds=20))
        Outbox.objects.filter(idempotency_key="a").update(
            status="sending", attempts=1, locked_until=at - timedelta(seconds=5)
        )
    elif mode not in ("idle", "job"):
        raise SystemExit(f"모르는 모드: {mode}")
    from sandcorp_kit.core import shutdown

    shutdown.GRACE = shutdown.RELEASE = CAP
    call_command("kit_worker", "--stop-after", STOP_AFTER, "--interval", "30")
    _say("RESULT " + json.dumps(_snapshot()))


if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.worker_stop_settings")
    os.environ["STOP_MODE"] = sys.argv[1]
    main(sys.argv[1])
