"""privacy 의 Slot(M0.1) — 파기 원장 `privacy.ledger`. 어댑터 모듈은 import 하지 않는다."""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.privacy.ledger import Ledger


def _retention_in_use() -> bool:
    from sandcorp_kit.privacy import retention

    return bool(retention.policies())


# 단수 자리, 테넌트 바인딩 없음(원장은 복원 대상 DB 와 독립된 곳에 하나). 바인딩이 없으면 암묵
# fake —
# `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 해석이 거부되어 보관 정책은 파기를 시작하지 못한다.
# 보관 정책을 하나도 등록하지 않은 설치는 이 자리를 점검하지 않는다(`active`).
ledger: Slot[Ledger] = Slot(
    "privacy.ledger",
    Ledger,
    fake="fake",
    adapters={
        "local": "sandcorp_kit.privacy.ledger_local.LocalLedger",
        "fake": "sandcorp_kit.privacy.ledger_fake.FakeLedger",
    },
    active=_retention_in_use,
)

SLOTS = Slots("privacy", [ledger])
