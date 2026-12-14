"""`manage.py kit_worker` — Outbox(와 등록된 일거리)를 처리하고 박동을 쓴다.

SIGTERM·SIGINT 를 받으면 새 일을 집지 않고, 도는 일은 `--stop-after` 초까지 기다린 뒤 끊어 놓아주고
종료 코드 0 으로 끝난다(`core.shutdown`, spec/modules/core.md 「종료 신호」). `--once` 는 처리기를
걸지 않는다 — 출력과 동작 그대로다.
"""

import logging
from argparse import ArgumentParser
from datetime import datetime

from sandcorp_kit.core import shutdown, worker
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.commands import KitCommand

log = logging.getLogger("sandcorp_kit.worker")


class Command(KitCommand):
    help = "Outbox 워커. --once 는 한 바퀴만 돈다."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--once", action="store_true", help="한 바퀴만 돌고 끝낸다")
        parser.add_argument("--id", default="", help="박동에 쓸 워커 id(기본 호스트:pid)")
        parser.add_argument("--interval", type=float, default=2.0, help="빈 바퀴 뒤 쉬는 초")
        parser.add_argument(
            "--stop-after",
            type=float,
            default=shutdown.STOP_AFTER,
            help=f"종료 신호 뒤 도는 일을 끊기까지 초(기본 {shutdown.STOP_AFTER:g})",
        )

    def handle(self, *args: object, **options: object) -> None:
        worker_id = str(options["id"]) or worker.default_worker_id()
        if bool(options["once"]):
            self._once(worker_id)
            return
        with shutdown.listen(float(str(options["stop_after"]))):
            try:
                self._loop(worker_id, float(str(options["interval"])))
            except shutdown.Interrupted:
                shutdown.acknowledge()  # 놓아주기는 일거리가 이미 마쳤다
            except shutdown.Abandoned:  # 놓아주기까지 상한을 넘겼다 — 남은 행은 임대 만료가 푼다
                log.warning("워커 %s: 종료 상한을 넘겨 놓아주기를 포기하고 끝낸다", worker_id)
        log.info("워커 %s: 종료 신호를 받아 끝냈다", worker_id)

    def _once(self, worker_id: str) -> None:
        worker.beat(worker_id)
        tally = worker.run_once(worker_id)
        self.stdout.write(
            f"done={tally.done} retried={tally.retried} dead={tally.dead}"
            f" unknown={tally.unknown} steps={tally.steps}"
        )

    def _loop(self, worker_id: str, interval: float) -> None:
        last_beat: datetime | None = None
        while not shutdown.requested():
            if last_beat is None or now() - last_beat >= worker.HEARTBEAT_EVERY:
                worker.beat(worker_id)
                last_beat = now()
            tally = worker.run_once(worker_id)
            if not tally.rows and not tally.steps:
                shutdown.wait(interval)
