"""commerce 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열).

판매 채널은 키가 닫힌 집합이다(`market` 오픈마켓·`mall` 자사몰류). 설정·바인딩이 없는 키는
`fake` 로 해석되고, 그런 키로는 동기화 작업을 만들지 않는다. 실제 어댑터는 이 키트에 없다."""

from sandcorp_kit.commerce.channel import ChannelAdapter
from sandcorp_kit.core.ext import Slot, Slots


def _never_implicit() -> bool:
    """설정에 적지 않은 키는 쓰지 않는 자리다 — 암묵 fake 를 점검하지 않는다."""
    return False


channel: Slot[ChannelAdapter] = Slot(
    "commerce.channel",
    ChannelAdapter,
    cardinality="keyed",
    keys=("market", "mall"),
    default=None,
    fake="fake",
    adapters={"fake": "sandcorp_kit.commerce.fake_channel.FakeChannel"},
    per_tenant=True,
    active=_never_implicit,
)

SLOTS = Slots("commerce", [channel])
