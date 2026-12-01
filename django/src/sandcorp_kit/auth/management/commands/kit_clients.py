"""`manage.py kit_clients list|add|allow-scope|disable` — 인가 서버 클라이언트.

- `add <client_id> --redirect-uri <uri>… [--confidential] [--first-party] [--scope <s>…]`.
  기밀 클라이언트의 비밀은 이때 **한 번만** 출력하고 해시로만 저장한다.
- `allow-scope <client_id> <scope>…`: 청할 수 있는 스코프를 더한다.
- `disable <client_id>`: 클라이언트를 끄고 그 토큰을 즉시 회수한다.
"""

from argparse import ArgumentParser
from collections.abc import Sequence
from typing import cast

from django.contrib.auth.hashers import make_password
from django.core.management.base import CommandError

from sandcorp_kit.auth.crypto import new_secret
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.commands import KitCommand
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

    def handle(self, *args: object, **options: object) -> None:
        action = options["action"]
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
            wanted = cast(Sequence[str], options["scopes"])
            row.allowed_scopes = sorted(normalize({*row.allowed_scopes, *wanted}))
            row.save(update_fields=["allowed_scopes"])
            self.stdout.write(f"{row.client_id} [{' '.join(row.allowed_scopes)}]")
        else:
            row.active = False
            row.save()  # post_save 가 grant 를 회수한다
            self.stdout.write(f"disabled {row.client_id}")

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
