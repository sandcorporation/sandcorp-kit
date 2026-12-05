"""사용량 운영 명령 — `kit_usage limit set|list`(spec/modules/usage.md 「관리 명령」).

- `kit_usage limit set <규칙 key> --tenant <slug> --limit <값> [--mode hard|soft] [--disable]
  --reason <까닭>`: 테넌트별 한도 값을 쓴다. 관리 명령은 `system` 주체(신뢰된 진입점, 이력
  `via=cli`)라 한도를 거치지 않고 값만 쓴다. 감사 한 행.
- `kit_usage limit list --tenant <slug>`: 효과 규칙·값·출처(`tenant`·`default`).
"""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal, trusted_entry
from sandcorp_kit.usage import limits
from sandcorp_kit.usage.rules import applied


def _tenant(slug: str) -> Tenant:
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None:
        raise NotFound("테넌트가 없다")
    return tenant


class Command(KitCommand):
    help = "사용량·한도: limit set|list --tenant <slug>"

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

    def handle(self, *args: object, **options: object) -> None:
        with with_tenant(_tenant(str(options["tenant"]))):
            if options["what"] == "list":
                self._list()
            else:
                self._set(options)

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
