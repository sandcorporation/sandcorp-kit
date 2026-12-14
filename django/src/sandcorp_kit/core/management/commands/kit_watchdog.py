"""`manage.py kit_watchdog [--once] [--dry-run]` — 워커 밖의 감시(M14 「상태 감시」)."""

import logging
import time
from argparse import ArgumentParser

from django.db import InterfaceError, OperationalError, close_old_connections

from sandcorp_kit.core import watchdog
from sandcorp_kit.core.commands import KitCommand


class Command(KitCommand):
    help = "감시 프로세스. 기본은 주기 루프(compose watchdog), --once 는 한 바퀴(systemd 타이머)."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--once", action="store_true", help="한 바퀴만 돌고 끝낸다")
        parser.add_argument("--dry-run", action="store_true", help="알리지 않고 문제만 쓴다")
        parser.add_argument("--interval", type=float, default=0.0, help="바퀴 사이 초(기본 설정값)")

    def handle(self, *args: object, **options: object) -> None:
        once = bool(options["once"])
        dry = bool(options["dry_run"])
        pause = float(str(options["interval"])) or watchdog.interval()
        self._conn_laps = (
            0  # 연속으로 연결 오류가 난 바퀴(루프 메모리, --once 는 이어질 바퀴가 없다)
        )
        while True:
            if not once:
                # 끊긴 연결을 치운다. 요청 신호가 없는 루프는 스스로 해야 DB 가 돌아오면 낫는다.
                close_old_connections()
            failed = self._pass(dry=dry, repeat=not once)
            if once:
                if failed:
                    raise SystemExit(1)
                return
            time.sleep(pause)

    def _pass(self, *, dry: bool, repeat: bool = False) -> bool:
        try:
            report = watchdog.run_once(notify=not dry)
        except Exception as error:  # 루프는 한 바퀴의 오류로 죽지 않는다(restart: always 도 있다)
            self.stderr.write(f"kit_watchdog 오류: {type(error).__name__}")
            if repeat and isinstance(error, (OperationalError, InterfaceError)):
                self._conn_laps += 1
                level = watchdog.connection_log_level(self._conn_laps)
            else:
                self._conn_laps = 0
                level = logging.ERROR
            watchdog.log.log(level, "감시 한 바퀴 실패: %s", type(error).__name__)  # 종류 이름만
            return True
        self._conn_laps = 0
        for problem in report.problems:
            self.stdout.write(f"문제 {problem.key}: {problem.message}")
        self.stdout.write(
            f"kit_watchdog: 문제 {len(report.problems)}건, 알림 {len(report.alerted)}건"
        )
        if report.failed:
            self.stderr.write("kit_watchdog: 알림이 한 곳에도 닿지 않았다")
        return report.failed
