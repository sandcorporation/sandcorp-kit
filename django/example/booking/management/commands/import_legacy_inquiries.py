"""옛 평문 문의 표를 문의함(`kit_inquiry`)으로 옮기는 일회 명령.

    python manage.py import_legacy_inquiries --tenant hanbit [--actor owner]

마이그레이션이 아니라 명령이다 — 진행률·재시도·키 오류를 보려면 명령이 낫다. 다시 돌려도 새 행은
없다(옛 행 번호가 `external_ref`). 거부된 행은 사유를 출력하고 끝에 오류로 끝낸다.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from booking import legacy_inquiries
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.effective import membership_scopes


class Command(BaseCommand):
    help = "옛 평문 문의 표를 문의함으로 옮긴다(앱 이전 길 견본)"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--tenant", required=True, help="들어갈 사이트(slug)")
        parser.add_argument(
            "--actor", default="owner", help="가져오기 권한이 있는 직원 사용자 이름"
        )

    def handle(self, *args: Any, **options: Any) -> None:  # Any: Django 명령 인자
        try:
            tenant = Tenant.objects.get(slug=options["tenant"])
            member = Membership.objects.get(tenant=tenant, user__username=options["actor"])
        except (Tenant.DoesNotExist, Membership.DoesNotExist) as error:
            raise CommandError("사이트나 직원을 찾을 수 없다") from error
        principal = Principal(
            iss=SESSION_ISSUER,
            sub=str(member.user_id),
            kind="user",
            via="web",
            user_id=str(member.user_id),
            tenant_id=tenant.pk,
            membership_id=member.pk,
            scopes=membership_scopes(member.pk),
        )
        with with_tenant(tenant):
            report = legacy_inquiries.run(principal)
        self.stdout.write(
            f"imported={report.imported} skipped={report.skipped} rejected={len(report.rejected)}"
        )
        for ref, fields in report.rejected.items():
            self.stdout.write(f"rejected legacy#{ref}: {fields}")
        if report.rejected:
            raise CommandError(
                f"{len(report.rejected)}건이 거부됐다 — 옛 데이터를 고쳐 다시 돌린다"
            )
