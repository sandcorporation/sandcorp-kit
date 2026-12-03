"""`manage.py kit_clients list|add|allow-scope|disable` — 인가 서버 클라이언트.

- `add <client_id> --redirect-uri <uri>… [--confidential] [--first-party] [--scope <s>…]`.
  기밀 클라이언트의 비밀은 이때 **한 번만** 출력하고 해시로만 저장한다.
- `allow-scope <client_id> <scope>…`: 청할 수 있는 스코프를 더한다. CIMD 행은 거부한다
  (`AUTH["CIMD_SCOPES"]` 를 따른다).
- `disable <client_id>`: 클라이언트를 끄고 그 토큰을 즉시 회수한다.

자원 서버 쪽(바깥 발급자의 서비스 클라이언트 `FederatedClient`)은 `federated` 하위 명령이다.
모두 `sandcorp_kit.auth.clients` 의 서비스 함수를 부를 뿐 규칙은 거기에만 있다.

- `federated add <iss> <client_id> <role> [--tenant <slug>] [--name <표시 이름>]`: 등록·역할 배정.
- `federated remove-role <iss> <client_id> <role> [--tenant <slug>]`: 역할 해제.
- `federated disable|enable <iss> <client_id>`: 끄기·켜기.
- `federated list [--iss <iss>]`.

`--tenant` 를 생략하면 단일 테넌트 모드의 기본 테넌트, 다중 모드면 오류다.
행위자는 `system` 주체 `cli:kit_clients`(via `cli`)이고, 바뀐 것이 없으면 `unchanged …` 를 찍는다.
"""

import argparse
from argparse import ArgumentParser
from collections.abc import Sequence
from typing import cast

from django.contrib.auth.hashers import make_password
from django.core.management.base import CommandError

from sandcorp_kit.auth import clients
from sandcorp_kit.auth.crypto import new_secret
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.core import ops
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.scopes import normalize


class Command(KitCommand):
    help = "인가 서버 클라이언트 목록·등록·스코프 허용·끄기"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        sub.add_parser("list")
        add = sub.add_parser("add")
        add.add_argument("client_id")
        add.add_argument("--name", default="")
        add.add_argument("--redirect-uri", action="append", required=True, dest="redirect_uris")
        add.add_argument("--scope", action="append", default=[], dest="scopes")
        add.add_argument("--confidential", action="store_true")
        add.add_argument("--first-party", action="store_true")
        allow = sub.add_parser("allow-scope")
        allow.add_argument("client_id")
        allow.add_argument("scopes", nargs="+")
        disable = sub.add_parser("disable")
        disable.add_argument("client_id")
        self._add_federated(sub)

    @staticmethod
    def _add_federated(sub: "argparse._SubParsersAction[ArgumentParser]") -> None:
        federated = sub.add_parser("federated", help="자원 서버의 서비스 클라이언트")
        verbs = federated.add_subparsers(dest="verb", required=True)
        add = verbs.add_parser("add")
        remove = verbs.add_parser("remove-role")
        for parser_ in (add, remove):
            parser_.add_argument("iss")
            parser_.add_argument("client_id")
            parser_.add_argument("role")
            parser_.add_argument("--tenant", default="", help="테넌트 slug")
        add.add_argument("--name", default="")
        for verb in ("disable", "enable"):
            toggle = verbs.add_parser(verb)
            toggle.add_argument("iss")
            toggle.add_argument("client_id")
        listing = verbs.add_parser("list")
        listing.add_argument("--iss", default="")

    def handle(self, *args: object, **options: object) -> None:
        action = options["action"]
        if action == "federated":
            self._federated(options)
            return
        if action == "list":
            for row in OAuthClient.objects.order_by("client_id"):
                state = "active" if row.active else "disabled"
                scopes = " ".join(row.allowed_scopes)
                self.stdout.write(f"{state} {row.type} {row.client_id} [{scopes}]")
            return
        client_id = str(options["client_id"])
        if action == "add":
            self._add(client_id, options)
            return
        found = OAuthClient.objects.filter(client_id=client_id).first()
        if found is None:
            raise CommandError(f"없는 클라이언트: {client_id}")
        row = found
        if action == "allow-scope":
            if row.metadata_url:  # 다음 요청이 설정값으로 되돌린다
                raise CommandError(f"CIMD 행은 CIMD_SCOPES 를 따른다: {client_id}")
            wanted = cast(Sequence[str], options["scopes"])
            row.allowed_scopes = sorted(normalize({*row.allowed_scopes, *wanted}))
            row.save(update_fields=["allowed_scopes"])
            self.stdout.write(f"{row.client_id} [{' '.join(row.allowed_scopes)}]")
        else:
            row.active = False
            row.save()  # post_save 가 grant 를 회수한다
            self.stdout.write(f"disabled {row.client_id}")

    def _federated(self, options: dict[str, object]) -> None:
        verb = options["verb"]
        if verb == "list":
            for info in clients.list_clients(str(options["iss"]) or None):
                state = "active" if info.active else "disabled"
                roles = " ".join(f"{r.tenant}:{r.role}" for r in info.roles)
                self.stdout.write(f"{state} {info.iss} {info.client_id} [{roles}]")
            return
        iss, client_id = str(options["iss"]), str(options["client_id"])
        who = ops.system_principal("cli:kit_clients", "cli")
        if verb in ("disable", "enable"):
            toggle = clients.disable_client if verb == "disable" else clients.enable_client
            done = toggle(iss, client_id, principal=who)
            word = ("disabled" if verb == "disable" else "enabled") if done.changed else "unchanged"
            self.stdout.write(f"{word} {iss} {client_id}")
            return
        tenant = self._tenant(str(options["tenant"]))
        role = str(options["role"])
        if verb == "add":
            added = clients.register_client(
                iss, client_id, role, tenant=tenant, name=str(options["name"]), principal=who
            )
            word = "added" if added.changed else "unchanged"
        else:
            removed = clients.remove_role(iss, client_id, role, tenant=tenant, principal=who)
            word = "removed-role" if removed.changed else "unchanged"
        self.stdout.write(f"{word} {iss} {client_id} {role}")

    @staticmethod
    def _tenant(slug: str) -> Tenant | None:
        if not slug:
            return None
        found = Tenant.objects.filter(slug=slug).first()
        if found is None:
            raise CommandError(f"없는 테넌트: {slug}")
        return found

    def _add(self, client_id: str, options: dict[str, object]) -> None:
        if OAuthClient.objects.filter(client_id=client_id).exists():
            raise CommandError(f"이미 있는 클라이언트: {client_id}")
        uris = list(cast(Sequence[str], options["redirect_uris"]))
        secret = new_secret() if options["confidential"] else None
        OAuthClient.objects.create(
            client_id=client_id,
            name=str(options["name"]) or client_id,
            type=OAuthClient.Type.PUBLIC if secret is None else OAuthClient.Type.CONFIDENTIAL,
            secret_hash="" if secret is None else make_password(secret),
            redirect_uris=uris,
            allowed_scopes=sorted(normalize(cast(Sequence[str], options["scopes"]))),
            first_party=bool(options["first_party"]),
            created_at=now(),
        )
        self.stdout.write(f"added {client_id}")
        if secret is not None:
            self.stdout.write(f"client_secret {secret}  # 다시 볼 수 없다")
