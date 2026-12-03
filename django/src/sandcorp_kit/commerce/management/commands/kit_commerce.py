"""상품 운영 명령 — `kit_commerce product add|list|archive|restore`·`kit_commerce sku add|active`.

테넌트마다 따로 돈다(`--tenant <slug>`). 옵션 축은 `--axis 이름=값1,값2`(최대 3번)로 준다.
"""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.commerce import catalog
from sandcorp_kit.commerce.models import Product
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal


def _axes(raw: list[str]) -> list[dict[str, object]]:
    axes: list[dict[str, object]] = []
    for text in raw:
        name, sep, values = text.partition("=")
        if not sep or not name:
            raise CommandError(f"--axis 는 이름=값1,값2 꼴이다: {text}")
        axes.append({"name": name, "values": values.split(",")})
    return axes


class Command(KitCommand):
    help = "상품·옵션·SKU 운영"

    def add_arguments(self, parser: ArgumentParser) -> None:
        sub = parser.add_subparsers(dest="action", required=True)
        product = sub.add_parser("product", help="상품")
        product.add_argument("what", choices=("add", "list", "archive", "restore"))
        product.add_argument("--tenant", required=True, help="테넌트 slug")
        product.add_argument("--id", default="", help="archive·restore 대상 상품 id")
        product.add_argument("--name", default="")
        product.add_argument("--cost", type=int, default=None)
        product.add_argument("--price", type=int, default=None, help="옵션 없는 상품의 가격")
        product.add_argument("--stock", type=int, default=0)
        product.add_argument("--axis", action="append", default=[], help="이름=값1,값2")
        sku = sub.add_parser("sku", help="SKU")
        sku.add_argument("what", choices=("add", "active"))
        sku.add_argument("--tenant", required=True, help="테넌트 slug")
        sku.add_argument("--product", default="", help="add 대상 상품 id")
        sku.add_argument("--id", default="", help="active 대상 SKU id")
        sku.add_argument("--value", action="append", default=[], help="축=값")
        sku.add_argument("--price", type=int, default=None)
        sku.add_argument("--stock", type=int, default=0)
        sku.add_argument("--on", action="store_true")
        sku.add_argument("--off", action="store_true")

    def handle(self, *args: object, **options: object) -> None:
        try:
            tenant = Tenant.objects.get(slug=str(options["tenant"]))
        except Tenant.DoesNotExist:
            raise CommandError(f"없는 테넌트: {options['tenant']}") from None
        who = system_principal("cli:kit_commerce", "cli")
        with with_tenant(tenant):
            if options["action"] == "product":
                self._product(who, options)
            else:
                self._sku(who, options)

    def _product(self, who: object, options: dict[str, object]) -> None:
        what = str(options["what"])
        if what == "list":
            for row in Product.objects.order_by("name"):
                self.stdout.write(f"{row.pk} {row.status} {row.name}")
        elif what == "add":
            row = catalog.create_product(
                who,  # type: ignore[arg-type]
                name=str(options["name"]),
                cost=options["cost"],  # type: ignore[arg-type]
                axes=_axes(options["axis"]),  # type: ignore[arg-type]
                price=options["price"],  # type: ignore[arg-type]
                stock=int(options["stock"]),  # type: ignore[call-overload]
            )
            self.stdout.write(f"{row.pk} {row.name}")
        else:
            act = catalog.archive_product if what == "archive" else catalog.restore_product
            row = act(who, str(options["id"]))  # type: ignore[arg-type]
            self.stdout.write(f"{row.pk} {row.status}")

    def _sku(self, who: object, options: dict[str, object]) -> None:
        if options["what"] == "add":
            values = dict(v.partition("=")[::2] for v in options["value"])  # type: ignore[attr-defined]
            row = catalog.create_sku(
                who,  # type: ignore[arg-type]
                str(options["product"]),
                values=values,
                price=options["price"],  # type: ignore[arg-type]
                stock=int(options["stock"]),  # type: ignore[call-overload]
            )
            self.stdout.write(f"{row.pk} {row.name}")
            return
        if bool(options["on"]) == bool(options["off"]):
            raise CommandError("active: --on 이나 --off 중 하나만 준다")
        row = catalog.set_sku_active(who, str(options["id"]), bool(options["on"]))  # type: ignore[arg-type]
        self.stdout.write(f"{row.pk} active={row.active}")
