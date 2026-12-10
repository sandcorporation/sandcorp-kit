"""설치 전이표(spec/modules/slack.md 「데이터 모델」) — 이 판은 `connected` 하나뿐이고 간선은 없다.

`needs_reconnect`·`disconnected` 와 간선(`mark_invalid`·`reconnect`·`disconnect`)은
뒤 티켓이 더한다.
"""

from __future__ import annotations

from sandcorp_kit.core.transitions import OPEN, StateMachine
from sandcorp_kit.slack.models import SlackInstallation

_S = SlackInstallation.Status

INSTALLATIONS = StateMachine(
    SlackInstallation,
    kinds={_S.CONNECTED: OPEN},
    initial={_S.CONNECTED},
    edges={},
)
