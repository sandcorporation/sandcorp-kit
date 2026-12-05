"""usage 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열).

두 자리 모두 비어도(`required=False`) 모듈은 뜬다 — 빈 자리는 내보내지도 대조하지도 않는다.
"""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.usage.exporting import (
    PRICE_SOURCE_KEYS,
    PULL,
    PUSH,
    LlmPriceSource,
    UsageExporter,
)


def _unused() -> bool:
    """설정에 바인딩을 적은 키만 점검한다 — 빈 키의 암묵 fake 를 운영 점검이 나무라지 않는다."""
    return False


price_source: Slot[LlmPriceSource] = Slot(
    "usage.price_source",
    LlmPriceSource,
    cardinality="keyed",
    keys=PRICE_SOURCE_KEYS,
    fake="fake",
    adapters={
        "litellm": "sandcorp_kit.usage.litellm.LitellmPriceSource",
        "fake": "sandcorp_kit.usage.fakes.FakePriceSource",
    },
    active=_unused,
)

exporter: Slot[UsageExporter] = Slot(
    "usage.exporter",
    UsageExporter,
    cardinality="keyed",
    keys=("langfuse", "prometheus"),
    fake="fake",
    adapters={
        "langfuse": "sandcorp_kit.usage.langfuse.LangfuseExporter",
        "prometheus": "sandcorp_kit.usage.prometheus.PrometheusExporter",
        "fake": "sandcorp_kit.usage.fakes.FakeExporter",
    },
    capabilities=(PUSH, PULL),
    requires={"langfuse": (PUSH,), "prometheus": (PULL,)},
    active=_unused,
)

SLOTS = Slots("usage", [price_source, exporter])
