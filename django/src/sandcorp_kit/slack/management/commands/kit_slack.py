"""Slack 운영 명령 — `kit_slack status`(테넌트별 설치 상태)·`kit_slack disconnect --tenant <slug>`.

`status` 는 읽기만 한다(봇 토큰은 출력하지 않는다). `disconnect` 는 `service.disconnect` —
감사·전이표가 HTTP·admin 과 같다. 연결(OAuth)은 브라우저로만 한다.
"""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal
from sandcorp_kit.slack import service
from sandcorp_kit.slack.models import SlackInstallation


class Command(KitCommand):
    help = "Slack 설치 상태 보기·연결 끊기"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        status = sub.add_parser("status", help="설치 상태(읽기만)")
        status.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        gone = sub.add_parser("disconnect", help="연결 끊기")
        gone.add_argument("--tenant", required=True, help="테넌트 slug")

    def handle(self, *args: object, **options: object) -> None:
        slug = str(options.get("tenant") or "")
        if options["action"] == "status":
            rows = SlackInstallation.objects.select_related("tenant").order_by("tenant__slug", "id")
            for row in rows.filter(tenant__slug=slug) if slug else rows:
                reason = f" {row.reconnect_reason}" if row.reconnect_reason else ""
                self.stdout.write(f"{row.tenant.slug} {row.team_id} {row.status}{reason}")
            return
        try:
            tenant = Tenant.objects.get(slug=slug)
        except Tenant.DoesNotExist:
            raise CommandError(f"없는 테넌트: {slug}") from None
        with with_tenant(tenant):
            try:
                service.disconnect(system_principal("cli:kit_slack", "cli"))
            except NotFound:
                raise CommandError(f"{slug}: 연결된 Slack 설치가 없다") from None
        self.stdout.write(f"{slug}: 연결을 끊었다")
