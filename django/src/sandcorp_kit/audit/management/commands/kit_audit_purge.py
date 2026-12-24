"""`manage.py kit_audit_purge [--database <별칭>]` — 보관 기간이 지난 감사 기록을 지운다.

`kit_jobs` 를 쓰지 않는 앱이 cron 에서 부른다. `purged=<행 수>` 를 적고, 끊긴 사슬이 있으면 그
사슬은 끊긴 곳에서 멈춘 채 종료 코드 1.
"""

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.audit.retention import purge_expired, retention
from sandcorp_kit.core.commands import KitCommand


class Command(KitCommand):
    help = "보관 기간(AUDIT.RETENTION)이 지난 감사·보안 기록을 지운다"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--database", default="default")

    def handle(self, *args: object, **options: str) -> None:
        if retention() is None:
            self.stdout.write("AUDIT.RETENTION 이 없다 — 지우지 않는다")
            return
        done = purge_expired(using=options["database"])
        self.stdout.write(f"purged={done.removed}")
        for name in done.broken:
            self.stdout.write(f"BROKEN {name}: 끊긴 곳에서 파기를 멈췄다 — kit_audit_verify")
        if done.broken:
            raise CommandError(f"끊긴 사슬 {len(done.broken)}개", returncode=1)
