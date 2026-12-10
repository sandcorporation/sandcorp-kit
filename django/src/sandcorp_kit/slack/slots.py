"""slack 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열).

단수 자리(테넌트 바인딩 없음 — Slack 앱은 설치하는 쪽이 하나다).
"""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.slack.api import SlackApi


def _never_implicit() -> bool:
    """`SLOTS["slack.api"]` 에 적은 설치만 운영 점검이 이 자리를 본다 — 계정의 `CLIENT_ID`·
    `CLIENT_SECRET` 은 어댑터 계정 옵션 한 자리(`kit_slack.E002` 가 본다)."""
    return False


api: Slot[SlackApi] = Slot(
    "slack.api",
    SlackApi,
    fake="fake",
    adapters={
        "http": "sandcorp_kit.slack.web_api.SlackHttpApi",
        "fake": "sandcorp_kit.slack.fake.FakeSlackApi",
    },
    active=_never_implicit,
)

SLOTS = Slots("slack", [api])
