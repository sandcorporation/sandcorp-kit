"""payments 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열)."""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.payments.gateway import (
    MANUAL_CONFIRM,
    PARTIAL_CANCEL,
    VIRTUAL_ACCOUNT,
    Gateway,
)

# 키는 PG 이름. 테넌트마다 상점(`per_tenant`) — 계정 옵션이 상점이다. 바인딩이 없으면 암묵 fake 이고
# `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 해석이 거부된다.
gateway: Slot[Gateway] = Slot(
    "payments.gateway",
    Gateway,
    cardinality="keyed",
    keys=("toss", "portone"),
    fake="fake",
    adapters={
        "toss": "sandcorp_kit.payments.toss.TossGateway",
        "portone": "sandcorp_kit.payments.portone.PortoneGateway",
        "fake": "sandcorp_kit.payments.fake.FakeGateway",
    },
    capabilities=(MANUAL_CONFIRM, PARTIAL_CANCEL, VIRTUAL_ACCOUNT),
    per_tenant=True,
)

SLOTS = Slots("payments", [gateway])
