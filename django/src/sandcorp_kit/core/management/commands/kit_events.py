"""`manage.py kit_events dead`·`kit_events requeue <id>` (spec/modules/core.md 「구독」).

재큐는 `kit_outbox requeue` 와 같은 한 길(`outbox.requeue`)·같은 훅(`core.event` 수신 기한)이다.
"""

from argparse import ArgumentParser
from typing import cast

from sandcorp_kit.core import events, outbox
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Outbox


class Command(KitCommand):
    help = "구독 사건: dead(배달 못 한 core.event 행 목록) | requeue <id>(다시 대기로)"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=["dead", "requeue"])
        parser.add_argument("row_id", nargs="?")

    def handle(self, *args: object, **options: object) -> None:
        if options["action"] == "dead":
            self._dead()
            return
        row_id = str(options["row_id"] or "")
        if not Outbox.objects.filter(pk=row_id, topic=events.TOPIC).exists():
            raise NotFound(f"구독 사건 행 {row_id!r} 이(가) 없다")
        row = outbox.requeue(row_id, actor="cli:kit_events")
        self.stdout.write(f"{row.pk} {row.topic} {row.status} max_attempts={row.max_attempts}")

    def _dead(self) -> None:
        rows = Outbox.objects.filter(topic=events.TOPIC, status=Outbox.Status.DEAD).order_by(
            "created_at", "id"
        )
        for row in rows:
            data = cast(dict[str, dict[str, object]], row.payload)
            name = data["envelope"]["name"]
            reason = row.last_error.splitlines()[0] if row.last_error else ""
            self.stdout.write(
                f"{row.pk} {name} {data['group']} tenant={row.tenant_id or '-'} {reason}"
            )
