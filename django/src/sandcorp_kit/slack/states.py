"""설치 전이표(spec/modules/slack.md 「데이터 모델」).

`connected → disconnected`(`disconnect`)만 이 판이 쓴다. `needs_reconnect` 와 간선 `mark_invalid`·
`reconnect` 는 토큰 무효 티켓(H05)이 더하고, 그때 `disconnect` 의 출발 상태도 `needs_reconnect` 를
품는다. 끝 상태에서 나가는 간선은 없다 — 해제한 team 의 새 연결은 새 줄이다.
"""

from __future__ import annotations

from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.slack.models import SlackInstallation

_S = SlackInstallation.Status

INSTALLATIONS = StateMachine(
    SlackInstallation,
    kinds={_S.CONNECTED: OPEN, _S.DISCONNECTED: DONE},
    initial={_S.CONNECTED},
    edges={
        "disconnect": Edge({_S.CONNECTED}, _S.DISCONNECTED),
    },
)
