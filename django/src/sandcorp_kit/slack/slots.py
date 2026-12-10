"""slack 의 Slot(M0.1) — 어댑터 모듈은 import 하지 않는다(이름표는 점 경로 문자열).

단수 자리(테넌트 바인딩 없음 — Slack 앱은 설치하는 쪽이 하나다).
"""

from sandcorp_kit.core.ext import Slot, Slots
from sandcorp_kit.slack.api import SlackApi
from sandcorp_kit.slack.conf import slack_settings


def _used() -> bool:
    """Slack 앱을 쓰는 설치(`SLACK.CLIENT_ID` 를 둔 곳)만 운영 점검이 이 자리를 본다."""
    return bool(slack_settings().get("CLIENT_ID"))


api: Slot[SlackApi] = Slot(
    "slack.api",
    SlackApi,
    fake="fake",
    adapters={
        "http": "sandcorp_kit.slack.web_api.SlackHttpApi",
        "fake": "sandcorp_kit.slack.fake.FakeSlackApi",
    },
    active=_used,
)

SLOTS = Slots("slack", [api])
