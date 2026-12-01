"""`manage.py kit_outbox requeue <id>` (spec/modules/core.md 「Outbox 재큐」)."""

from argparse import ArgumentParser

from sandcorp_kit.core import outbox
from sandcorp_kit.core.commands import KitCommand


class Command(KitCommand):
    help = "Outbox: requeue <id>(dead·unknown 행을 다시 대기로)"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=["requeue"])
        parser.add_argument("row_id")

    def handle(self, *args: object, **options: object) -> None:
        row = outbox.requeue(str(options["row_id"]), actor="cli:kit_outbox")
        self.stdout.write(f"{row.pk} {row.topic} {row.status} max_attempts={row.max_attempts}")
