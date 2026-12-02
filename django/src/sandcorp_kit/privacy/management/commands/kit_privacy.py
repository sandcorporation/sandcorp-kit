"""개인정보 운영 명령 — `access-review`(접속기록 점검 보고서)·`verify`(접속기록 사슬 검사)·
`purge-access-log`(보관 기간이 지난 접속기록 파기). 테넌트마다 따로 돈다."""

from __future__ import annotations

import json
from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.privacy import access, review


class Command(KitCommand):
    help = "접속기록 점검·검증·보관 파기"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        report = sub.add_parser("access-review", help="대량 다운로드·업무 시간 밖 조회 점검 보고서")
        report.add_argument("--since", default="", help="YYYY-MM-DD(기본 30일 전)")
        report.add_argument("--until", default="", help="YYYY-MM-DD(기본 지금)")
        report.add_argument("--json", action="store_true", help="JSON 으로")
        sub.add_parser("verify", help="접속기록 해시 사슬 검사")
        sub.add_parser("purge-access-log", help="보관 기간이 지난 접속기록 파기")
        for parser_ in sub.choices.values():
            parser_.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")

    def handle(self, *args: object, **options: object) -> None:
        slug = str(options.get("tenant") or "")
        found = Tenant.objects.order_by("pk")
        action = str(options["action"])
        broken = 0
        for tenant in found.filter(slug=slug) if slug else found:
            with with_tenant(tenant):
                if action == "access-review":
                    broken += self._review(tenant.slug, options)
                elif action == "verify":
                    broken += self._verify(tenant.slug)
                else:
                    self.stdout.write(f"{tenant.slug}: 파기 {access.purge_expired()}")
        if broken:
            raise CommandError(f"끊긴 사슬 {broken}개", returncode=1)

    def _verify(self, slug: str) -> int:
        count, brk = access.verify()
        self.stdout.write(f"ok {slug} {count}" if brk is None else f"BROKEN {slug} {brk}")
        return 0 if brk is None else 1

    def _review(self, slug: str, options: dict[str, object]) -> int:
        since = review.parse_day(str(options["since"])) if options.get("since") else None
        until = review.parse_day(str(options["until"])) if options.get("until") else None
        report = review.review(since, until)
        if options.get("json"):
            self.stdout.write(json.dumps({slug: report.as_json()}, ensure_ascii=False))
        else:
            self.stdout.write(f"{slug}: 기록 {report.total}건, 표시 {len(report.flagged)}건")
            for item in report.flagged:
                self.stdout.write(
                    f"  {item.at} {item.actor_display or item.user_id} {item.action} "
                    f"{item.target_type} x{item.count} [{','.join(item.flags)}] {item.reason}"
                )
            if not report.chain_ok:
                self.stdout.write(f"  사슬 끊김: {report.chain_break}")
        return 0 if report.chain_ok else 1
