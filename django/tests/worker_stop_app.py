"""`kit_worker` 종료 신호 시험의 자식 프로세스 앱 — 처리기·예약 작업·일거리를 앱 적재 때 등록한다
(등록부는 적재 뒤 봉인된다). 모드는 `STOP_MODE`(`tests/worker_stop_child.py`)."""

import os
import sys

from django.apps import AppConfig

SENT: list[str] = []


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _work(row: object) -> None:
    """막힌 읽기로 일하는 처리기. 시험이 `go` 를 주면 끝나고, 아니면 끊긴다(처리기가 `except
    Exception` 으로 삼키려 해도 끊김은 `BaseException` 이라 지나간다)."""
    from sandcorp_kit.core.models import Outbox

    assert isinstance(row, Outbox)
    SENT.append(row.idempotency_key)
    _say(f"started {row.idempotency_key}")
    try:
        sys.stdin.buffer.readline()
    except Exception:
        _say("swallowed")


def _idle_step(worker_id: str) -> int:
    _say("started idle")
    return 0


def _job(run: object) -> None:
    _say("started job")
    try:
        sys.stdin.buffer.readline()
    except Exception:
        _say("swallowed")


class StopConfig(AppConfig):
    name = "tests.worker_stop_app"
    label = "worker_stop_app"

    def ready(self) -> None:
        from sandcorp_kit.core import outbox, worker
        from sandcorp_kit.jobs import registry

        mode = os.environ.get("STOP_MODE", "")
        if mode == "idle":
            worker.add_step(_idle_step)
        elif mode in ("short", "long"):
            outbox.register("stop.work", outbox.FunctionHandler(_work))
        elif mode == "job":
            registry.periodic("stop.job", cron="* * * * *", scope="global", retries=1)(_job)
