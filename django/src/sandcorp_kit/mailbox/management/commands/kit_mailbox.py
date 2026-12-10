"""메일함 운영 명령 — `kit_mailbox status`·`kit_mailbox disconnect <연결 id>`.

테넌트마다 따로 돈다(`--tenant <slug>`, 단일 모드는 생략). 토큰·client secret 은 찍지 않는다.
"""

from __future__ import annotations

import contextlib
from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.mailbox import service
from sandcorp_kit.mailbox.models import MailConnection


class Command(KitCommand):
    help = "메일함 연결: status · disconnect <연결 id> (--tenant <slug>, 단일 모드는 생략)"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        status = sub.add_parser("status", help="연결 목록과 상태")
        status.add_argument("--tenant", default="", help="테넌트 slug")
        disconnect = sub.add_parser("disconnect", help="연결 끊기(토큰 지움, Google 은 철회도)")
        disconnect.add_argument("connection", help="연결 id")
        disconnect.add_argument("--tenant", default="", help="테넌트 slug")

    def handle(self, *args: object, **options: object) -> None:
        slug = str(options["tenant"])
        if not slug and tenancy() == "multi":
            raise CommandError("--tenant <slug> 가 필요하다")
        scope: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
        if slug:
            try:
                scope = with_tenant(Tenant.objects.get(slug=slug))
            except Tenant.DoesNotExist:
                raise CommandError(f"없는 테넌트: {slug}") from None
        with scope:
            if options["action"] == "status":
                self._status()
            else:
                self._disconnect(str(options["connection"]))

    def _status(self) -> None:
        for row in MailConnection.objects.order_by("connected_at", "pk"):
            reason = f" {row.reason}" if row.reason else ""
            self.stdout.write(f"{row.pk} {row.provider} {row.address} {row.status}{reason}")

    def _disconnect(self, connection_id: str) -> None:
        who = system_principal("cli:kit_mailbox", "cli")
        line = service.disconnect(who, connection_id)
        self.stdout.write(f"{line.pk} {line.status}")
