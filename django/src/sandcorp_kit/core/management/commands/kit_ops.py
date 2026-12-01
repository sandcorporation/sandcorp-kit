"""`manage.py kit_ops set <이름>=<값>… (--tenant <slug> | --global) --reason <까닭>`.

신뢰된 쓰기 진입점(spec/modules/core.md 「운영 설정」) — `system` 주체·이력 `via=cli`. 값은 JSON
리터럴로 읽고(`24`·`true`·`"1.5"`), JSON 이 아니면 글 그대로다.
"""

import json
from argparse import ArgumentParser
from typing import cast

from django.core.management.base import CommandError

from sandcorp_kit.core import ops
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant


def _value(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return text


class Command(KitCommand):
    help = "운영 설정: set <이름>=<값>… (--tenant <slug> | --global) --reason <까닭>"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=["set"])
        parser.add_argument("pairs", nargs="+", metavar="이름=값")
        where = parser.add_mutually_exclusive_group(required=True)
        where.add_argument("--tenant", metavar="slug")
        where.add_argument("--global", dest="is_global", action="store_true")
        parser.add_argument("--reason", required=True)

    def handle(self, *args: object, **options: object) -> None:
        values: dict[str, object] = {}
        for pair in cast(list[str], options["pairs"]):
            name, sep, text = str(pair).partition("=")
            if not sep or not name:
                raise CommandError(f"<이름>=<값> 꼴이 아니다: {pair}")
            values[name] = _value(text)
        tenant: Tenant | None = None
        if not options["is_global"]:
            tenant = Tenant.objects.filter(slug=str(options["tenant"])).first()
            if tenant is None:
                raise NotFound("테넌트가 없다")
        row = ops.update_ops_settings(
            ops.system_principal("cli:kit_ops", "cli"),
            values,
            tenant=tenant,
            reason=str(options["reason"]),
            entry=ops.trusted_entry("cli"),
        )
        for name in sorted(values):
            self.stdout.write(
                f"{row.scope_key} {name}={json.dumps(row.values.get(name))} v{row.version}"
            )
