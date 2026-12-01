"""`manage.py kit_keys list|rotate <alg>|revoke <kid>` — 인가 서버 서명 키.

- `rotate EdDSA|RS256`: 새 활성 키. 옛 키는 `retired` 로 JWKS 에 남아 옛 토큰 만료까지 검증된다.
- `revoke <kid>`: 유출 키. JWKS 에서 즉시 빠지고 그 kid 로 서명한 토큰은 다음 요청부터 거부된다.
개인키는 출력하지 않는다.
"""

from argparse import ArgumentParser
from typing import cast

from django.core.management.base import CommandError

from sandcorp_kit.auth import keys
from sandcorp_kit.auth.models import SigningKey
from sandcorp_kit.core.commands import KitCommand


class Command(KitCommand):
    help = "인가 서버 서명 키 목록·회전·회수"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        sub.add_parser("list")
        rotate = sub.add_parser("rotate")
        rotate.add_argument("alg", choices=keys.ALGS)
        revoke = sub.add_parser("revoke")
        revoke.add_argument("kid")

    def handle(self, *args: object, **options: str) -> None:
        action = options["action"]
        if action == "rotate":
            row = keys.rotate(cast(keys.Alg, options["alg"]))
            self.stdout.write(f"active {row.alg} {row.kid}")
        elif action == "revoke":
            try:
                row = keys.revoke(options["kid"])
            except SigningKey.DoesNotExist as error:
                raise CommandError(f"없는 kid: {options['kid']}") from error
            self.stdout.write(f"revoked {row.alg} {row.kid}")
        else:
            for row in SigningKey.objects.order_by("alg", "created_at"):
                self.stdout.write(f"{row.status} {row.alg} {row.kid} {row.created_at.isoformat()}")
