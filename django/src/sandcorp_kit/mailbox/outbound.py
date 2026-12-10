"""바깥 HTTP 의 시험 이음매 — 공급자 호출은 모두 관문(`core.outbound`) 전송기를 거친다.

시험은 `use_network(FakeNetwork(...).network)` 로 해석기·연결기를 바꾸고 실네트워크를 쓰지 않는다
(`auth` 의 `use_network` 와 별개다).
"""

from __future__ import annotations

from contextlib import AbstractContextManager

from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.override import Override

_network: Override[Network] = Override()


def network() -> Network | None:
    """공급자 호출이 쓸 `Network`. 바꾸지 않았으면 None(관문 기본 — 실네트워크)."""
    return _network.current()


def use_network(value: Network) -> AbstractContextManager[Network]:
    return _network.use(value)
