"""운영 설정 관리 명령.

- `kit_ops set <이름>=<값>… (--tenant <slug> | --global) --reason <까닭>` — 신뢰된 쓰기 진입점
  (spec/modules/core.md 「운영 설정」), `system` 주체·이력 `via=cli`. 값은 JSON 리터럴로 읽고
  (`24`·`true`·`"1.5"`), JSON 이 아니면 글 그대로다.
- `kit_ops list [--tenant <slug> | --global]` — 값·출처. 빼면 단일 모드는 기본 테넌트, 다중 모드는
  전역. 운영자 셸이라 `read_scope` 로 숨기지 않는다.
- `kit_ops restore-global` — 적용 뒤 사라진 전역 행을 다시 만든다(`kit_core.W132` 의 복구 길).
"""

import json
from argparse import ArgumentParser
from typing import cast

from django.core.management.base import CommandError

from sandcorp_kit.core import ops
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import default_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant


def _tenant(slug: str) -> Tenant:
    tenant = Tenant.objects.filter(slug=slug).first()
    if tenant is None:
        raise NotFound("테넌트가 없다")
    return tenant


def _value(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return text


class Command(KitCommand):
    help = (
        "운영 설정: set <이름>=<값>… (--tenant <slug> | --global) --reason <까닭> | list"
        " | restore-global"
    )

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=["set", "list", "restore-global"])
        parser.add_argument("pairs", nargs="*", metavar="이름=값")
        where = parser.add_mutually_exclusive_group()
        where.add_argument("--tenant", metavar="slug")
        where.add_argument("--global", dest="is_global", action="store_true")
        parser.add_argument("--reason")

    def handle(self, *args: object, **options: object) -> None:
        if options["action"] == "list":
            self._list(options)
            return
        if options["action"] == "restore-global":
            if options["pairs"] or options["tenant"] is not None or options["reason"] is not None:
                raise CommandError("restore-global: 다른 인자를 받지 않는다")
            created = ops.restore_global_row()
            self.stdout.write("* 전역 행을 다시 만들었다" if created else "* 전역 행이 이미 있다")
            return
        if not options["pairs"]:
            raise CommandError("set: <이름>=<값> 이 하나 이상 필요하다")
        if not options["is_global"] and options["tenant"] is None:
            raise CommandError("set: --tenant <slug> 나 --global 중 하나가 필요하다")
        if options["reason"] is None:
            raise CommandError("set: --reason 이 필요하다")
        values: dict[str, object] = {}
        for pair in cast(list[str], options["pairs"]):
            name, sep, text = str(pair).partition("=")
            if not sep or not name:
                raise CommandError(f"<이름>=<값> 꼴이 아니다: {pair}")
            values[name] = _value(text)
        tenant = None if options["is_global"] else _tenant(str(options["tenant"]))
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

    def _list(self, options: dict[str, object]) -> None:
        if options["pairs"] or options["reason"] is not None:
            raise CommandError("list: 이름=값·--reason 을 받지 않는다")
        tenant: Tenant | None
        if options["is_global"]:
            tenant = None
        elif options["tenant"] is not None:
            tenant = _tenant(str(options["tenant"]))
        else:
            tenant = default_tenant() if tenancy() == "single" else None
        where = "*" if tenant is None else tenant.slug
        for view in ops.list_settings(tenant):
            value = json.dumps(view["value"], ensure_ascii=False)
            self.stdout.write(f"{where} {view['name']}={value} ({view['source']})")
