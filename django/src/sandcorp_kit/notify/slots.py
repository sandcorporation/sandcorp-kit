"""notify 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열)."""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.notify.channels import LOOKUP, TRACKS_DELIVERY, Channel

channel: Slot[Channel] = Slot(
    "notify.channel",
    Channel,
    cardinality="keyed",
    keys=("email", "sms", "lms", "alimtalk"),
    default={"email": "smtp", "sms": "solapi", "lms": "solapi", "alimtalk": "solapi"},
    fake="fake",
    adapters={
        "smtp": "sandcorp_kit.notify.smtp.SmtpChannel",
        "solapi": "sandcorp_kit.notify.solapi.SolapiChannel",
        "fake": "sandcorp_kit.notify.fake.FakeChannel",
    },
    capabilities=(LOOKUP, TRACKS_DELIVERY),
    # 알림톡이 최종 실패하면 문자로(`sms` 는 길이에 따라 `lms` — M6). 판단·문구·1회는 delivery.
    fallback={"alimtalk": "sms"},
    per_tenant=True,
)

SLOTS = Slots("notify", [channel])
