"""mailbox 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열)."""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.mailbox.provider import Provider

# 단수 자리 — 클라이언트 키(`MICROSOFT_CLIENT_ID`·`MICROSOFT_CLIENT_SECRET`)는 계정 `OPTIONS` 다.
# 바인딩이 없으면 암묵 fake 이고 `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 밖에서는 해석이 거부된다.
provider: Slot[Provider] = Slot(
    "mailbox.provider",
    Provider,
    fake="fake",
    adapters={
        "http": "sandcorp_kit.mailbox.providers.HttpProvider",
        "fake": "sandcorp_kit.mailbox.providers.FakeProvider",
    },
)

SLOTS = Slots("mailbox", [provider])
