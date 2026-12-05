"""공개 데모 데이터를 지금 초기화한다 — 매일 04:00 작업(`demo.public.reset`)과 같은 일.

    python manage.py demo_reset              무조건
    python manage.py demo_reset --if-stale   시드 판이 DB 의 판과 다를 때만(배포 스크립트가 쓴다)

출력은 `seed_version=current|reset` 한 줄뿐이다(경로·값을 찍지 않는다).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from public import conf, reset, seedstamp


class Command(BaseCommand):
    help = "공개 데모 데이터를 초기화한다(--if-stale: 시드 판이 다를 때만)"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--if-stale", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        if not conf.enabled():
            raise CommandError("공개 데모 모드가 아니다")
        if options["if_stale"]:
            ran = seedstamp.reset_if_stale()
        else:
            reset.reset_all()
            ran = True
        self.stdout.write("seed_version=reset" if ran else "seed_version=current")
