"""`manage.py kit_worker` — Outbox(와 등록된 일거리)를 처리하고 박동을 쓴다."""

import time
from argparse import ArgumentParser
from datetime import datetime

from django.core.management.base import BaseCommand

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import now


class Command(BaseCommand):
    help = "Outbox 워커. --once 는 한 바퀴만 돈다."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--once", action="store_true", help="한 바퀴만 돌고 끝낸다")
        parser.add_argument("--id", default="", help="박동에 쓸 워커 id(기본 호스트:pid)")
        parser.add_argument("--interval", type=float, default=2.0, help="빈 바퀴 뒤 쉬는 초")

    def handle(self, *args: object, **options: object) -> None:
        worker_id = str(options["id"]) or worker.default_worker_id()
        once = bool(options["once"])
        interval = float(str(options["interval"]))
        last_beat: datetime | None = None
        while True:
            if last_beat is None or now() - last_beat >= worker.HEARTBEAT_EVERY:
                worker.beat(worker_id)
                last_beat = now()
            tally = worker.run_once(worker_id)
            if once:
                self.stdout.write(
                    f"done={tally.done} retried={tally.retried} dead={tally.dead}"
                    f" unknown={tally.unknown} steps={tally.steps}"
                )
                return
            if not tally.rows and not tally.steps:
                time.sleep(interval)
