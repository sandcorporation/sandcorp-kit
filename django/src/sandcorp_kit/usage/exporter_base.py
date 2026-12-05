"""내보내기 어댑터의 기본 클래스 — 능력 하나만 가진 어댑터가 나머지를 막는다.

(어댑터 클래스라 `slots.py` 가 import 하는 `exporting` 과 따로 둔다.)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.ext import Adapter
from sandcorp_kit.usage.exporting import MetricRow


class ExporterBase(Adapter):
    """능력 하나만 가진 어댑터가 나머지를 막는 기본 구현."""

    def push(self, event: Mapping[str, object]) -> None:
        raise NotFound(f"{self.name}: push 를 하지 않는 내보내기다")

    def render(self, rows: Sequence[MetricRow], tenant: str) -> str:
        raise NotFound(f"{self.name}: pull 을 하지 않는 내보내기다")
