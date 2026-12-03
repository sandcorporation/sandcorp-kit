"""판매 채널 동기화(spec/modules/commerce.md 「판매 채널」).

상품·재고가 바뀌면 같은 트랜잭션에서 Outbox 행을 쓰고(`enqueue_*`), 워커가 채널을 부른다 — 주문·
결제 트랜잭션 안에서는 채널을 부르지 않는다. 작업은 보낼 때 **그때의 최신** 재고·revision 을
읽어 보내므로 늦게 재시도된 옛 작업도 최신 값을 채널에 둔다. 재전송은 채널이 `revision`
(SKU id + `Sku.stock_revision`)으로 거른다. 어댑터 실패는 워커의 재시도·불확실 갈래를 그대로 쓴다
(`Transient` 재시도, `Rejected` 포기, `NeedsHuman` 불확실)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Protocol

from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, transaction

from sandcorp_kit.commerce.models import ChannelSync, Product, Sku
from sandcorp_kit.core import outbox
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound, Rejected
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.outbox import Seen
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped, scoped_update
from sandcorp_kit.perm.check import require

TOPIC: Final = "commerce.channel.sync"
KIND_STOCK: Final = "stock"
KIND_PRODUCT: Final = "product"
SCOPE_PRODUCT = "commerce.product"


@dataclass(frozen=True, slots=True)
class SkuPayload:
    id: str
    name: str
    price: int
    active: bool


@dataclass(frozen=True, slots=True)
class ProductPayload:
    """채널로 나가는 상품 — 원가(`cost`)는 담지 않는다. 재고는 `push_stock` 으로만 보낸다."""

    id: str
    name: str
    description: str
    status: str
    skus: tuple[SkuPayload, ...]


class ChannelAdapter(Protocol):
    def push_product(self, product: ProductPayload) -> None: ...

    def push_stock(self, sku_id: str, stock: int, revision: int) -> None:
        """멱등 키는 (SKU, `revision`) — 채널은 이미 받은 값 이하의 `revision` 을 무시한다."""
        ...


def bound_keys() -> list[str]:
    """동기화할 채널 키 — 설정·바인딩이 있는 키만(암묵 fake 는 작업을 만들지 않는다). 설정이 잘못돼
    해석에 실패하는 키도 포함한다: 주문·결제를 막지 않고 워커에서 눈에 보이게 실패한다."""
    from sandcorp_kit.commerce.slots import channel

    keys: list[str] = []
    for key in channel.keys or ():
        try:
            if channel.describe(key).source == "implicit_fake":
                continue
        except ImproperlyConfigured:
            pass
        keys.append(key)
    return keys


def enqueue_stock(sku_id: str) -> None:
    """재고가 바뀐 같은 트랜잭션에서 부른다(`commerce.stock.apply_delta`) — 방금 올린 revision 이
    멱등 키에 들어가, 같은 변경은 한 번만 쌓이고 다음 변경은 따로 쌓인다."""
    keys = bound_keys()
    if not keys:
        return
    revision = Sku.objects.filter(pk=sku_id).values_list("stock_revision", flat=True).get()
    for key in keys:
        outbox.enqueue(
            TOPIC,
            {"kind": KIND_STOCK, "channel": key, "sku": sku_id},
            idempotency_key=f"stock:{key}:{sku_id}:{revision}",
        )


def enqueue_product(product_id: str) -> None:
    """상품·SKU 가 바뀐 같은 트랜잭션에서 부른다(`commerce.catalog`). 변경마다 작업 하나."""
    for key in bound_keys():
        outbox.enqueue(
            TOPIC,
            {"kind": KIND_PRODUCT, "channel": key, "product": product_id},
            idempotency_key=f"product:{key}:{product_id}:{new_ulid()}",
        )


def resync(principal: Principal, product_id: str, *, force: bool = False) -> int:
    """운영자가 상품(과 그 SKU 재고)을 채널에 다시 보내게 한다 — 만든 작업 수를 돌려준다.

    `force` 면 이 상품 SKU 의 재고 반영 기록을 지워 같은 revision 도 다시 보낸다
    (채널이 값을 잃은 경우).
    묶인 채널이 없으면 `Rejected`(`no_channel`), 없는 상품이면 `NotFound`."""
    if principal.kind != "system":
        require(principal, SCOPE_PRODUCT)
    try:
        product = get_scoped(Product, product_id)
    except Product.DoesNotExist:
        raise NotFound("상품이 없다") from None
    keys = bound_keys()
    if not keys:
        raise Rejected.at("channel", "no_channel", "묶인 판매 채널이 없다")
    with transaction.atomic():
        if force:
            sku_ids = list(Sku.objects.filter(product=product).values_list("pk", flat=True))
            ChannelSync.objects.filter(subject_type=KIND_STOCK, subject_id__in=sku_ids).delete()
        enqueue_product(product.pk)
    return len(keys)


def _record(channel: str, kind: str, subject_id: str, revision: int, stock: int | None) -> None:
    """채널별 마지막 반영 기록 — revision 이 내려가지 않는다(조건부 UPDATE, 없으면 INSERT)."""
    values = {"revision": revision, "stock": stock, "applied_at": now()}
    rows = ChannelSync.objects.filter(
        channel=channel, subject_type=kind, subject_id=subject_id, revision__lte=revision
    )
    if scoped_update(rows, **values):
        return
    try:
        with transaction.atomic():
            ChannelSync(channel=channel, subject_type=kind, subject_id=subject_id, **values).save(
                force_insert=True
            )
    except IntegrityError:
        # 다른 일꾼이 먼저 만들었다 — 더 높은 revision 이면 그대로 둔다.
        scoped_update(rows, **values)


def _applied_revision(channel: str, kind: str, subject_id: str) -> int | None:
    return (
        ChannelSync.objects.filter(channel=channel, subject_type=kind, subject_id=subject_id)
        .values_list("revision", flat=True)
        .first()
    )


def _send_stock(adapter: ChannelAdapter, channel: str, sku_id: str) -> None:
    """보내는 순간의 최신 재고·revision 을 읽어 보낸다(잠금 없이 — 채널 호출은 잠금 밖이다)."""
    current = Sku.objects.filter(pk=sku_id).values("stock", "stock_revision").first()
    if current is None:
        return  # SKU 가 사라졌다 — 보낼 것이 없다
    revision = int(current["stock_revision"])
    applied = _applied_revision(channel, KIND_STOCK, sku_id)
    if applied is not None and applied >= revision:
        return
    adapter.push_stock(sku_id, int(current["stock"]), revision)
    _record(channel, KIND_STOCK, sku_id, revision, int(current["stock"]))


def _send_product(adapter: ChannelAdapter, channel: str, product_id: str) -> None:
    product = Product.objects.filter(pk=product_id).first()
    if product is None:
        raise NotFound("상품이 없다")
    skus = list(Sku.objects.filter(product=product).order_by("id"))
    adapter.push_product(
        ProductPayload(
            id=product.pk,
            name=product.name,
            description=product.description,
            status=product.status,
            skus=tuple(SkuPayload(s.pk, s.name, s.price, s.active) for s in skus),
        )
    )
    _record(channel, KIND_PRODUCT, product_id, 0, None)
    for sku in skus:
        _send_stock(adapter, channel, sku.pk)


class SyncHandler:
    """Outbox 처리기 — 워커가 행의 테넌트 문맥 안에서 부른다."""

    def send(self, row: Outbox) -> None:
        from sandcorp_kit.commerce.slots import channel as slot

        key = str(row.payload.get("channel", ""))
        kind = row.payload.get("kind")
        adapter = slot.resolve(key)
        if kind == KIND_STOCK:
            _send_stock(adapter, key, str(row.payload["sku"]))
        elif kind == KIND_PRODUCT:
            _send_product(adapter, key, str(row.payload["product"]))
        else:
            raise Rejected(f"알 수 없는 채널 작업: {kind!r}")

    def lookup(self, row: Outbox) -> Seen:
        """앞 시도가 어디까지 갔는지 모른다 — 반영 기록이 최신이면 끝, 아니면 다시 보낸다."""
        key = str(row.payload.get("channel", ""))
        if row.payload.get("kind") != KIND_STOCK:
            return Seen.NOT_FOUND
        sku_id = str(row.payload["sku"])
        current = Sku.objects.filter(pk=sku_id).values_list("stock_revision", flat=True).first()
        applied = _applied_revision(key, KIND_STOCK, sku_id)
        if current is None or (applied is not None and applied >= current):
            return Seen.DONE
        return Seen.NOT_FOUND

    def failed(self, row: Outbox, error: str) -> None:
        return None
