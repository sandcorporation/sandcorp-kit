"""usage 의 fake 어댑터 — 시험·데모용(원칙 「외부 연동마다 가짜」)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar

from sandcorp_kit.core.ext import AccountRef, Adapter
from sandcorp_kit.usage.exporter_base import ExporterBase
from sandcorp_kit.usage.exporting import PULL, PUSH, MetricRow
from sandcorp_kit.usage.pricing import Price
from sandcorp_kit.usage.prometheus import render_text

FAKE_PRICE_ACCOUNT = AccountRef("usage.price_source", "fake", "default", "default")
FAKE_EXPORT_ACCOUNT = AccountRef("usage.exporter", "fake", "default", "default")


class FakePriceSource(Adapter):
    """정한 표(`prices`)를 그대로 돌려준다 — 외부 없음."""

    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True

    def __init__(
        self,
        options: Mapping[str, object] | None = None,
        *,
        account: AccountRef = FAKE_PRICE_ACCOUNT,
        prices: Mapping[str, Price] | None = None,
    ) -> None:
        super().__init__(options or {}, account=account)
        self.prices: dict[str, Price] = dict(prices or {})

    def fetch(self) -> dict[str, Price]:
        return dict(self.prices)


class FakeExporter(ExporterBase):
    """보낸 사건을 `pushed` 에 쌓는다. `fail` 의 오류를 차례로 하나씩 던진다(보내지 않음)."""

    name: ClassVar[str] = "fake"
    fake: ClassVar[bool] = True
    capabilities: ClassVar[frozenset[str]] = frozenset({PUSH, PULL})

    def __init__(
        self,
        options: Mapping[str, object] | None = None,
        *,
        account: AccountRef = FAKE_EXPORT_ACCOUNT,
        fail: Sequence[Exception] = (),
    ) -> None:
        super().__init__(options or {}, account=account)
        self.pushed: list[dict[str, object]] = []
        self.fail: list[Exception] = list(fail)

    def push(self, event: Mapping[str, object]) -> None:
        if self.fail:
            raise self.fail.pop(0)
        self.pushed.append(dict(event))

    def render(self, rows: Sequence[MetricRow], tenant: str) -> str:
        return render_text(rows, tenant)
