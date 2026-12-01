"""`manage.py kit_mcp_tools [--check]` — 도구·스코프 표(spec/modules/mcp.md 「도구」).

줄마다 `<이름> <스코프> <read|write> <ok|unregistered>`. `unregistered` 는 도구 스코프가 인가 서버
`AUTH["SCOPES"]` 에 없다는 뜻 — 클라이언트가 그 스코프를 청할 수 없어 도구를 영영 못 부른다.
`--check` 면 그런 도구가 있을 때 실패한다(배포 전 검사).
"""

from argparse import ArgumentParser
from collections.abc import Sequence
from typing import cast

from django.core.management.base import CommandError

from sandcorp_kit.auth.conf import auth_section
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.mcp.registry import all_tools


class Command(KitCommand):
    help = "MCP 도구와 스코프 표, 인가 서버 스코프 등록 대조"

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--check", action="store_true")

    def handle(self, *args: object, **options: object) -> None:
        offered = frozenset(cast(Sequence[str], auth_section().get("SCOPES", [])))
        missing: list[str] = []
        for entry in all_tools():
            state = "ok" if has_scope(offered, entry.scope) else "unregistered"
            if state != "ok":
                missing.append(entry.name)
            mode = "read" if entry.read_only else "write"
            self.stdout.write(f"{entry.name} {entry.scope} {mode} {state}")
        if options["check"] and missing:
            raise CommandError("인가 서버에 없는 스코프의 도구: " + ", ".join(missing))
