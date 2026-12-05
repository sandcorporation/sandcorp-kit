"""사용량 운영 명령 — `kit_usage limit set|list`·`expire`·`prune`·`prices-diff`·`recompute`.

(spec/modules/usage.md 「관리 명령」)

- `kit_usage limit set <규칙 key> --tenant <slug> --limit <값> [--mode hard|soft] [--disable]
  --reason <까닭>`: 테넌트별 한도 값을 쓴다. 관리 명령은 `system` 주체(신뢰된 진입점, 이력
  `via=cli`)라 한도를 거치지 않고 값만 쓴다. 감사 한 행.
- `kit_usage limit list --tenant <slug>`: 효과 규칙·값·출처(`tenant`·`default`).
- `kit_usage expire [--tenant <slug>]`: 시한이 지난 열린 예약을 예약액으로 확정하고 카운터와
  열린 예약을 대조한다(주기 작업 `usage.expire` 와 같은 일 — `kit_jobs` 없이 바깥 cron 으로).
- `kit_usage prune [--tenant <slug>]`: 창이 끝난 지 2일 넘은 카운터 행을 지운다.
  `--tenant` 를 빼면 모든 테넌트를 차례로 돈다.
- `kit_usage prices-diff [--source litellm] [--tolerance 1%] [--check]`: 원천(Slot
  `usage.price_source`)의 단가와 `USAGE["PRICES"]` 를 **견주기만** 한다(표를 고치지 않는다).
  `--check` 면 차이가 있을 때 종료 코드 1.
- `kit_usage recompute --from D --to D [--tenant <slug>] [--apply]`: 기본은 dry-run(바뀔 버킷·
  비용 차이만 찍는다), `--apply` 가 `cost_usd`·`unpriced_requests` 를 지금 단가표로 다시 쓴다.
  카운터는 건드리지 않고 `source="import"` 행은 건너뛴다.
"""

from __future__ import annotations

from argparse import ArgumentParser
from datetime import date

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal, trusted_entry
from sandcorp_kit.usage import limits, prices_diff, recompute, reservation
from sandcorp_kit.usage.exporting import PRICE_SOURCE_KEYS
from sandcorp_kit.usage.pricing import Price
from sandcorp_kit.usage.rules import applied


def _tenant(slug: str) -> Tenant:
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None:
        raise NotFound("테넌트가 없다")
    return tenant


def _unit(unit: Price) -> str:
    return f"{unit.input}/{unit.output}/{unit.cached}"


def _tenants(slug: object) -> list[Tenant]:
    if slug:
        return [_tenant(str(slug))]
    return list(Tenant.objects.order_by("slug"))


class Command(KitCommand):
    help = (
        "사용량·한도: limit set|list --tenant <slug> · expire|prune [--tenant <slug>] · "
        "prices-diff · recompute --from D --to D"
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        limit = sub.add_parser("limit", help="테넌트별 한도 값")
        limit.add_argument("what", choices=("set", "list"))
        limit.add_argument("rule_key", nargs="?", default="", help="set 대상 규칙 key")
        limit.add_argument("--tenant", required=True, help="테넌트 slug")
        limit.add_argument("--limit", type=int, default=None, dest="value")
        limit.add_argument("--mode", choices=limits.MODES, default=None)
        limit.add_argument("--disable", action="store_true", help="규칙을 끈다(한도를 걸지 않음)")
        limit.add_argument("--reason", default="")
        for name, text in (
            ("expire", "시한이 지난 열린 예약을 확정"),
            ("prune", "끝난 창의 카운터 행을 지움"),
        ):
            sweep = sub.add_parser(name, help=text)
            sweep.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        diff = sub.add_parser("prices-diff", help="원천의 단가와 우리 단가표를 대조(고치지 않음)")
        diff.add_argument("--source", choices=PRICE_SOURCE_KEYS, default=PRICE_SOURCE_KEYS[0])
        diff.add_argument("--tolerance", default="1%", help="단가 차이 허용 오차(기본 1%%)")
        diff.add_argument("--check", action="store_true", help="차이가 있으면 종료 코드 1")
        again = sub.add_parser("recompute", help="일 버킷 비용을 지금 단가표로 다시 계산")
        again.add_argument("--from", dest="start", required=True, help="시작 날짜 YYYY-MM-DD")
        again.add_argument("--to", dest="end", required=True, help="끝 날짜 YYYY-MM-DD")
        again.add_argument("--tenant", default="", help="테넌트 slug(없으면 모두)")
        again.add_argument("--apply", action="store_true", help="쓴다(없으면 dry-run)")

    def handle(self, *args: object, **options: object) -> None:
        action = options["action"]
        if action in ("expire", "prune"):
            self._sweep(str(action), options["tenant"])
            return
        if action == "prices-diff":
            self._prices_diff(options)
            return
        if action == "recompute":
            self._recompute(options)
            return
        with with_tenant(_tenant(str(options["tenant"]))):
            if options["what"] == "list":
                self._list()
            else:
                self._set(options)

    def _sweep(self, action: str, slug: object) -> None:
        for tenant in _tenants(slug):
            with with_tenant(tenant):
                if action == "prune":
                    self.stdout.write(f"{tenant.slug} pruned={reservation.prune()}")
                    continue
                report = reservation.expire()
                self.stdout.write(
                    f"{tenant.slug} expired={report.expired} skipped={report.skipped} "
                    f"failed={report.failed} mismatches={len(report.mismatches)}"
                )

    def _prices_diff(self, options: dict[str, object]) -> None:
        from sandcorp_kit.usage.slots import price_source

        tolerance = prices_diff.parse_tolerance(str(options["tolerance"]))
        remote = price_source.resolve(str(options["source"])).fetch()
        used: set[str] = set()
        for tenant in _tenants(""):
            with with_tenant(tenant):
                used |= prices_diff.recent_models()
        found = prices_diff.diff(remote, used, tolerance)
        for item in found.missing:
            theirs = "unknown" if item.remote is None else _unit(item.remote)
            self.stdout.write(f"missing {item.name} remote={theirs}")
        for entry in found.different:
            self.stdout.write(
                f"different {entry.name} ours={_unit(entry.ours)} remote={_unit(entry.theirs)}"
            )
        for name in found.ours_only:
            self.stdout.write(f"ours_only {name}")
        self.stdout.write(
            f"missing={len(found.missing)} different={len(found.different)} "
            f"ours_only={len(found.ours_only)}"
        )
        if options["check"] and found:
            raise CommandError("단가 표가 원천과 다르다", returncode=1)

    def _recompute(self, options: dict[str, object]) -> None:
        try:
            start, end = (
                date.fromisoformat(str(options["start"])),
                date.fromisoformat(str(options["end"])),
            )
        except ValueError as error:
            raise CommandError("--from·--to 는 YYYY-MM-DD") from error
        if start > end:
            raise CommandError("--from 이 --to 보다 늦다")
        write = bool(options["apply"])
        for tenant in _tenants(options["tenant"]):
            with with_tenant(tenant):
                computed = recompute.plan(start, end)
                line = (
                    f"{tenant.slug} scanned={computed.scanned} "
                    f"would_change={len(computed.changes)} "
                    f"skipped_import={computed.skipped_import} delta_usd={computed.total_delta}"
                )
                if not write:
                    self.stdout.write(f"{line} dry-run")
                    continue
                done = recompute.apply(computed)
                self.stdout.write(
                    f"{line} updated={done.updated} changed_since_read={done.changed_since_read}"
                )

    def _list(self) -> None:
        for entry in applied():
            rule = entry.rule
            state = "off" if not entry.enabled else rule.mode
            self.stdout.write(
                f"{rule.key} {rule.scope}/{rule.measure}/{rule.window} limit={rule.limit} "
                f"{state} ({entry.source}) v{entry.version}"
            )

    def _set(self, options: dict[str, object]) -> None:
        rule_key = str(options["rule_key"])
        value = options["value"]
        if not rule_key or not isinstance(value, int):
            raise CommandError("set: <규칙 key> 와 --limit <값> 이 필요하다")
        mode = options["mode"]
        row = limits.set_limit(
            system_principal("cli:kit_usage", "cli"),
            rule_key,
            limit=value,
            mode=None if mode is None else str(mode),
            enabled=not options["disable"],
            reason=str(options["reason"]),
            entry=trusted_entry("cli"),
        )
        state = "on" if row.enabled else "off"
        self.stdout.write(f"{row.rule_key} limit={row.limit} {row.mode} {state} v{row.version}")
