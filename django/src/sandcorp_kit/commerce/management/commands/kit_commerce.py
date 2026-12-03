"""상품 운영 명령 — `kit_commerce product add|list|archive|restore`·`kit_commerce sku add|active`·
`kit_commerce stock adjust|list`·`kit_commerce order list|cancel|fulfill`·
`kit_commerce channel status|resync`.

테넌트마다 따로 돈다(`--tenant <slug>`). 옵션 축은 `--axis 이름=값1,값2`(최대 3번)로 준다.
"""

from __future__ import annotations

from argparse import ArgumentParser

from django.core.management.base import CommandError

from sandcorp_kit.commerce import catalog, channel, service, stock
from sandcorp_kit.commerce.models import ChannelSync, Order, Product, StockMovement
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
        inventory = sub.add_parser("stock", help="재고 조정·변동 장부")
        inventory.add_argument("what", choices=("adjust", "list"))
        inventory.add_argument("--tenant", required=True, help="테넌트 slug")
        inventory.add_argument("--sku", default="", help="대상 SKU id (list 는 걸러 보기)")
        inventory.add_argument("--delta", type=int, default=None, help="늘리면 +, 줄이면 -")
        inventory.add_argument("--reason", default="")
        inventory.add_argument("--restock", action="store_true", help="환불·반품 뒤 재입고")
        inventory.add_argument("--key", default=None, help="같은 요청을 한 번만 반영하는 키")

        orders = sub.add_parser("order", help="주문 조회·취소·이행")
        orders.add_argument("what", choices=("list", "cancel", "fulfill"))
        orders.add_argument("--tenant", required=True, help="테넌트 slug")
        orders.add_argument("--id", default="", help="cancel·fulfill 대상 주문 id")
        orders.add_argument("--status", default="", help="list 를 상태로 거르기")

        sales = sub.add_parser("channel", help="판매 채널 동기화")
        sales.add_argument("what", choices=("status", "resync"))
        sales.add_argument("--tenant", required=True, help="테넌트 slug")
        sales.add_argument("--product", default="", help="resync 대상 상품 id")
        sales.add_argument("--force", action="store_true", help="반영 기록을 지우고 다시 보낸다")

    def handle(self, *args: object, **options: object) -> None:
        try:
            tenant = Tenant.objects.get(slug=str(options["tenant"]))
        except Tenant.DoesNotExist:
            raise CommandError(f"없는 테넌트: {options['tenant']}") from None
        who = system_principal("cli:kit_commerce", "cli")
        with with_tenant(tenant):
            if options["action"] == "product":
                self._product(who, options)
            elif options["action"] == "stock":
                self._stock(who, options)
            elif options["action"] == "order":
                self._order(who, options)
            elif options["action"] == "channel":
                self._channel(who, options)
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

    def _stock(self, who: object, options: dict[str, object]) -> None:
        if options["what"] == "list":
            rows = StockMovement.objects.order_by("-created_at", "-id")
            if options["sku"]:
                rows = rows.filter(sku_id=str(options["sku"]))
            for row in rows:
                when = row.created_at.isoformat()
                self.stdout.write(f"{when} {row.sku_id} {row.cause} {row.delta:+d} {row.reason}")
            return
        movement = stock.adjust_stock(
            who,  # type: ignore[arg-type]
            str(options["sku"]),
            options["delta"],
            reason=options["reason"],
            restock=bool(options["restock"]),
            dedupe_key=options["key"],
        )
        self.stdout.write(f"{movement.pk} {movement.sku_id} {movement.cause} {movement.delta:+d}")

    def _order(self, who: object, options: dict[str, object]) -> None:
        what = str(options["what"])
        if what == "list":
            rows = Order.objects.order_by("-created_at", "-id")
            if options["status"]:
                rows = rows.filter(status=str(options["status"]))
            for row in rows:
                self.stdout.write(f"{row.pk} {row.status} {row.total} {row.buyer_id}")
            return
        act = service.cancel if what == "cancel" else service.fulfill
        row = act(who, str(options["id"]))  # type: ignore[arg-type]
        self.stdout.write(f"{row.pk} {row.status}")

    def _channel(self, who: object, options: dict[str, object]) -> None:
        if options["what"] == "status":
            self.stdout.write(f"channels {' '.join(channel.bound_keys()) or '-'}")
            for row in ChannelSync.objects.order_by("channel", "subject_type", "subject_id"):
                self.stdout.write(
                    f"{row.channel} {row.subject_type} {row.subject_id} rev={row.revision} "
                    f"stock={row.stock if row.stock is not None else '-'}"
                )
            return
        if not options["product"]:
            raise CommandError("resync: --product 를 준다")
        count = channel.resync(
            who,  # type: ignore[arg-type]
            str(options["product"]),
            force=bool(options["force"]),
        )
        self.stdout.write(f"{options['product']} jobs={count}")
