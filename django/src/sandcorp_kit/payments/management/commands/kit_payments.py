"""결제 운영 명령 — `kit_payments refetch`(미확정 재조회)·`kit_payments webhook <PG>`(웹훅 주소).

웹훅 주소의 비밀은 만들 때 **한 번만** 출력한다(해시만 저장). 테넌트마다 따로 돈다.
"""

from __future__ import annotations

from argparse import ArgumentParser

from django.urls import reverse

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.payments import service


class Command(KitCommand):
    help = "결제 재조회·웹훅 주소"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        again = sub.add_parser("refetch", help="미확정 결제를 PG 에서 다시 조회")
        again.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        hook = sub.add_parser("webhook", help="웹훅 주소 만들기")
        hook.add_argument("gateway")
        hook.add_argument("--tenant", required=True, help="테넌트 slug")

    def _tenants(self, slug: str) -> list[Tenant]:
        found = Tenant.objects.order_by("pk")
        return list(found.filter(slug=slug) if slug else found)

    def handle(self, *args: object, **options: object) -> None:
        action, slug = str(options["action"]), str(options.get("tenant") or "")
        if action == "webhook":
            for tenant in self._tenants(slug):
                with with_tenant(tenant):
                    endpoint, token = service.create_webhook_endpoint(str(options["gateway"]))
                path = reverse(
                    "kit-payments-webhook", kwargs={"gateway": endpoint.gateway, "token": token}
                )
                self.stdout.write(f"웹훅 주소(이번 한 번만 보인다): {path}")
            return
        checked = changed = stuck = 0
        for tenant in self._tenants(slug):
            with with_tenant(tenant):
                report = service.refetch_open()
            checked += report.checked
            changed += report.changed
            stuck += report.stuck
        self.stdout.write(f"조회 {checked} 변경 {changed} 오래된 미확정 {stuck}")
