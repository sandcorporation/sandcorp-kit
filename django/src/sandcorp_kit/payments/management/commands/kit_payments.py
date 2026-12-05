"""결제 운영 명령 — `kit_payments refetch`(미확정 재조회)·`kit_payments webhook <PG>`(웹훅 주소)·
`kit_payments settlement close|drift`(정산 마감·마감 뒤 차이 보기).

웹훅 주소의 비밀은 만들 때 **한 번만** 출력한다(해시만 저장). 테넌트마다 따로 돈다.
"""

from __future__ import annotations

from argparse import ArgumentParser

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.reverse import kit_reverse
from sandcorp_kit.payments import service, settlement
from sandcorp_kit.payments.models import SettlementPeriod


class Command(KitCommand):
    help = "결제 재조회·웹훅 주소"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        again = sub.add_parser("refetch", help="미확정 결제를 PG 에서 다시 조회")
        again.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        hook = sub.add_parser("webhook", help="웹훅 주소 만들기")
        hook.add_argument("gateway")
        hook.add_argument("--tenant", required=True, help="테넌트 slug")
        settle = sub.add_parser("settlement", help="정산 마감·차이 보기")
        settle.add_argument("what", choices=("close", "drift"))
        settle.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        settle.add_argument("--period", default="", help="drift 대상 기간 key(예: 2026-11)")

    def _tenants(self, slug: str) -> list[Tenant]:
        found = Tenant.objects.order_by("pk")
        return list(found.filter(slug=slug) if slug else found)

    def handle(self, *args: object, **options: object) -> None:
        action, slug = str(options["action"]), str(options.get("tenant") or "")
        if action == "webhook":
            for tenant in self._tenants(slug):
                with with_tenant(tenant):
                    endpoint, token = service.create_webhook_endpoint(str(options["gateway"]))
                path = kit_reverse(
                    "kit-payments-webhook", kwargs={"gateway": endpoint.gateway, "token": token}
                )
                self.stdout.write(f"웹훅 주소(이번 한 번만 보인다): {path}")
            return
        if action == "settlement":
            self._settlement(str(options["what"]), slug, str(options.get("period") or ""))
            return
        checked = changed = stuck = 0
        for tenant in self._tenants(slug):
            with with_tenant(tenant):
                report = service.refetch_open()
            checked += report.checked
            changed += report.changed
            stuck += report.stuck
        self.stdout.write(f"조회 {checked} 변경 {changed} 오래된 미확정 {stuck}")

    def _settlement(self, what: str, slug: str, key: str) -> None:
        for tenant in self._tenants(slug):
            with with_tenant(tenant):
                if what == "close":
                    report = settlement.close_due()
                    self.stdout.write(
                        f"{tenant.slug}: 열림 {report.opened} 닫힘 {report.closed} "
                        f"재개 {report.resumed}"
                    )
                    continue
                period = SettlementPeriod.objects.filter(key=key).first()
                if period is None:
                    self.stdout.write(f"{tenant.slug}: 기간 {key or '(--period 필요)'} 없음")
                    continue
                gap = settlement.drift(period)
                self.stdout.write(f"{tenant.slug}: 차이 {len(gap)}곳")
                for target, delta in gap.items():
                    self.stdout.write(
                        f"  {target}: 매출 {delta['gross']:+d} 환불 {delta['refunded']:+d} "
                        f"수수료 {delta['fee']:+d}"
                    )
