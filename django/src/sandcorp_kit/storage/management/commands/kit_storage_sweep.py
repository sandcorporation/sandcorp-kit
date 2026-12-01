"""처리 안 된 올리기(pending, 기본 하루 지남)를 테넌트마다 지운다 — 임시·불변 키 객체도.

버킷 수명 주기 규칙이 없는 어댑터(local·fake)의 「하루 뒤 정리」. 주기 실행은 운영 몫(M14).
"""

from __future__ import annotations

from argparse import ArgumentParser
from datetime import timedelta

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.storage import service


class Command(KitCommand):
    help = "처리 안 된 올리기를 지운다"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--hours", type=int, default=24)

    def handle(self, *args: object, **options: object) -> None:
        hours = options["hours"]
        assert isinstance(hours, int)
        total = 0
        for tenant in Tenant.objects.order_by("pk"):
            with with_tenant(tenant):
                total += service.sweep(timedelta(hours=hours))
        self.stdout.write(f"지운 올리기 {total}")
