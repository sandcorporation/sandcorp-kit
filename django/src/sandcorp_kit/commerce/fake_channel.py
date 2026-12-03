"""fake 판매 채널 — 시험·데모용(원칙 「외부 연동마다 가짜」).

채널 쪽 상태(`Shop`)는 어댑터 인스턴스 밖에 둔다 — 경계는 해석마다 새 인스턴스를 만들기 때문이다.
경계가 만든 인스턴스는 (테넌트, 계정 ID) 하나가 가게 하나이고, 시험이 직접 만든 인스턴스
(`FakeChannel()` — 옵션 없음)는 자기만의 가게를 갖는다. 모든 호출은 `JOURNAL` 에 테넌트와
함께 남는다."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import ClassVar

from sandcorp_kit.commerce.channel import ProductPayload
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.ext import AccountRef, Adapter

FAKE_ACCOUNT = AccountRef("commerce.channel", "fake", "default", "default")


@dataclass(slots=True)
class Call:
    kind: str  # product · stock
    tenant: str
    account_id: str
    ref: str  # 상품 id 또는 SKU id
    stock: int | None = None
    revision: int | None = None
    applied: bool = True  # 낮은·같은 revision 이라 무시했으면 False


@dataclass(slots=True)
class Shop:
    """채널이 가진 값 — 상품 목록과 SKU 별 (재고, 받은 가장 높은 revision)."""

    products: dict[str, ProductPayload] = field(default_factory=dict)
    stock: dict[str, int] = field(default_factory=dict)
    revision: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class Faults:
    """시험이 심는 채널 장애 — `fail` 은 호출마다 하나씩 던지고(반영 안 함), `lose` 가 양수면 그
    횟수만큼 호출을 반영한 뒤 응답이 사라진 것처럼 `Transient` 를 던진다."""

    fail: list[Exception] = field(default_factory=list)
    lose: int = 0


# 경계가 만든 인스턴스가 함께 쓰는 장애 — 해석마다 새 인스턴스가 생기므로 인스턴스 밖에 둔다.
FAULTS = Faults()
# 경계가 만든 인스턴스가 함께 쓰는 가게 — (테넌트 slug, 계정 ID).
SHOPS: dict[tuple[str, str], Shop] = {}
# 모든 fake 호출(시험·데모가 읽는다). 시험이 직접 만든 인스턴스의 호출도 담는다.
JOURNAL: deque[Call] = deque(maxlen=2000)


def reset() -> None:
    """시험 사이에 상태를 비운다."""
    SHOPS.clear()
    JOURNAL.clear()
    FAULTS.fail.clear()
    FAULTS.lose = 0


def shop_for(tenant: str, account_id: str) -> Shop:
    return SHOPS.setdefault((tenant, account_id), Shop())


def _tenant_slug() -> str:
    tenant = current_tenant_or_none()
    return tenant.slug if tenant is not None else ""


class FakeChannel(Adapter):
    """`push_stock` 은 이미 받은 가장 높은 revision 이하이면 무시한다(채널의 멱등). 장애는 `Faults`
    — 경계가 만든 인스턴스는 공유 `FAULTS`, 직접 만든 인스턴스는 생성자 인자로 만든 자기 것."""

    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    capabilities: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self,
        options: Mapping[str, object] | None = None,
        *,
        account: AccountRef = FAKE_ACCOUNT,
        fail: list[Exception] | None = None,
        lose_response: int = 0,
    ) -> None:
        super().__init__(options or {}, account=account)
        self._private = options is None
        self._own = Shop()
        self.faults = FAULTS if options is not None else Faults(list(fail or []), lose_response)
        self.calls: list[Call] = []

    @property
    def shop(self) -> Shop:
        if self._private:
            return self._own
        return shop_for(_tenant_slug(), self.account.id)

    def _record(self, call: Call) -> None:
        self.calls.append(call)
        JOURNAL.append(call)

    def _lose(self) -> None:
        if self.faults.lose > 0:
            self.faults.lose -= 1
            raise Transient("채널 응답이 돌아오지 않았다")

    def push_product(self, product: ProductPayload) -> None:
        guard_effect("판매 채널 push_product")
        if self.faults.fail:
            raise self.faults.fail.pop(0)
        self.shop.products[product.id] = product
        self._record(Call("product", _tenant_slug(), self.account.id, product.id))
        self._lose()

    def push_stock(self, sku_id: str, stock: int, revision: int) -> None:
        guard_effect("판매 채널 push_stock")
        if self.faults.fail:
            raise self.faults.fail.pop(0)
        shop = self.shop
        applied = revision > shop.revision.get(sku_id, -1)
        if applied:
            shop.stock[sku_id] = stock
            shop.revision[sku_id] = revision
        self._record(
            Call("stock", _tenant_slug(), self.account.id, sku_id, stock, revision, applied)
        )
        self._lose()
