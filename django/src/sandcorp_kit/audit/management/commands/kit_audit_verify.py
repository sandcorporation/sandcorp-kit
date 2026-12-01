"""`manage.py kit_audit_verify [--chain <이름>]` — 감사 해시 사슬의 끊김을 찾는다.

사슬마다 한 줄(`ok <사슬> <행 수>` 또는 `BROKEN <사슬> #<칸>: <까닭>`). 끊긴 사슬이 하나라도
있으면 종료 코드 1.
"""

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.audit.chain import verify
from sandcorp_kit.core.commands import KitCommand


class Command(KitCommand):
    help = "감사 해시 사슬(HASH_CHAIN)의 끊김을 찾는다"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--chain", help="이 사슬만 본다(예: change:<tenant_id>)")
        parser.add_argument("--database", default="default")

    def handle(self, *args: object, **options: str | None) -> None:
        broken = 0
        for name, count, brk in verify(options["chain"], using=options["database"] or "default"):
            if brk is None:
                self.stdout.write(f"ok {name} {count}")
            else:
                broken += 1
                self.stdout.write(f"BROKEN {brk}")
        if broken:
            raise CommandError(f"끊긴 사슬 {broken}개", returncode=1)
