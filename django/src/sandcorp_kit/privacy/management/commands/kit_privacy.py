"""개인정보 운영 명령.

테넌트마다 도는 것: `access-review`(접속기록 점검 보고서)·`verify`(접속기록 사슬 검사)·
`purge-access-log`(보관 기간이 지난 접속기록 파기)·`purge`(보관 정책에 따른 정보주체 파기).
배포 전체에 한 번: `keys`(키 상태)·`rotate`·`retire`·`destroy`·`reindex`(키 운영),
`reapply-purges`(백업 복원 뒤 파기 원장 다시 적용)."""

from __future__ import annotations

import json
from argparse import ArgumentParser
from pathlib import Path

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError, KitError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.privacy import access, keys, ledger, retention, review

DEPLOYMENT_ACTIONS = ("keys", "rotate", "retire", "destroy", "reindex", "reapply-purges")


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
        purge = sub.add_parser("purge", help="보관 정책에 따른 정보주체 파기")
        purge.add_argument("--dry-run", action="store_true", help="지우지 않고 건수만")
        for parser_ in sub.choices.values():
            parser_.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        sub.add_parser("keys", help="암호화 키 상태")
        sub.add_parser("rotate", help="옛 키로 봉인된 값을 쓰기 키로 다시 봉인")
        sub.add_parser("reindex", help="블라인드 인덱스를 지금의 인덱스 키로 다시 계산")
        for name in ("retire", "destroy"):
            one = sub.add_parser(name, help=f"키 {name}")
            one.add_argument("kid", help="키 id")
        replay = sub.add_parser("reapply-purges", help="복원한 DB 에 파기 원장을 다시 적용")
        replay.add_argument("--ledger", required=True, help="파기 원장 폴더(ROOT)")
        replay.add_argument("--since", default="", help="이 날 이후 줄만(YYYY-MM-DD)")

    def handle(self, *args: object, **options: object) -> None:
        action = str(options["action"])
        if action in DEPLOYMENT_ACTIONS:
            self._deployment(action, options)
            return
        slug = str(options.get("tenant") or "")
        found = Tenant.objects.order_by("pk")
        broken = 0
        for tenant in found.filter(slug=slug) if slug else found:
            with with_tenant(tenant):
                if action == "access-review":
                    broken += self._review(tenant.slug, options)
                elif action == "verify":
                    broken += self._verify(tenant.slug)
                elif action == "purge":
                    self._purge(tenant.slug, bool(options.get("dry_run")))
                else:
                    self.stdout.write(f"{tenant.slug}: 파기 {access.purge_expired()}")
        if broken:
            raise CommandError(f"끊긴 사슬 {broken}개", returncode=1)

    def _purge(self, slug: str, dry_run: bool) -> None:
        for name, policy in retention.policies().items():
            count = retention.run_policy(policy, dry_run=dry_run)
            self.stdout.write(f"{slug}: {name} {'대상' if dry_run else '파기'} {count}")
        if not dry_run:
            self.stdout.write(f"{slug}: 법정 보관 만료 파기 {retention.release_holds()}")

    def _deployment(self, action: str, options: dict[str, object]) -> None:
        try:
            if action == "keys":
                self._keys()
            elif action == "rotate":
                run = keys.rotate()
                self.stdout.write(f"rotate {run.status} {run.done}/{run.total} → {run.target_kid}")
                if run.status == "failed":
                    skipped = run.total - run.done
                    self.stdout.write(
                        f"건너뜀 {skipped}건 — 풀 수 없는 값, 복구 키를 적재한 뒤 다시 돌린다"
                    )
                if run.status != run.Status.DONE:
                    raise CommandError(
                        "풀 수 없는 값이 있다 — 복구 키를 적재하고 다시 돌린다", returncode=1
                    )
            elif action == "retire":
                record = keys.retire(str(options["kid"]))
                self.stdout.write(f"retired {record.kid}")
            elif action == "destroy":
                record = keys.destroy(str(options["kid"]))
                self.stdout.write(f"destroyed {record.kid}")
            elif action == "reindex":
                self.stdout.write(f"reindex {keys.reindex()}")
            else:
                self._reapply(options)
        except (KitError, KitConfigError) as error:
            raise CommandError(str(error), returncode=1) from error

    def _keys(self) -> None:
        found = keys.status()
        self.stdout.write(f"쓰기 키 {found.current}")
        self.stdout.write(
            f"운영 {','.join(found.operating)} 복구 {','.join(found.recovery) or '-'}"
        )
        self.stdout.write(
            f"운영에서 뺌 {','.join(found.retired) or '-'} 폐기 {','.join(found.destroyed) or '-'}"
        )
        for kid, count in sorted(found.by_kid.items()):
            self.stdout.write(f"  {kid}: {count}건")
        if found.plaintext:
            self.stdout.write(f"  봉인 전: {found.plaintext}건")
        for label in found.unindexed:
            self.stdout.write(f"  인덱스 비어 있음: {label}")

    def _reapply(self, options: dict[str, object]) -> None:
        folder = Path(str(options["ledger"]))
        if not folder.is_dir():
            raise CommandError(f"원장 폴더가 없다: {folder}", returncode=1)
        since = review.parse_day(str(options["since"])) if options.get("since") else None
        entries = list(ledger.read_tree(folder, since))
        tail = ledger.tail_of_tree(folder)
        count = retention.reapply_purges(entries, tail)
        self.stdout.write(f"reapply 줄 {len(entries)} 다시 파기 {count}")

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
