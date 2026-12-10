"""설치 전이표(spec/modules/slack.md 「데이터 모델」, 벡터 `spec/vectors/slack/transitions.json`).

`connected → needs_reconnect`(`mark_invalid`: Slack 이 토큰을 무효라 했거나 앱이 지워졌다)·
`needs_reconnect → connected`(`reconnect`: 같은 테넌트의 재설치)·`{둘} → disconnected`
(`disconnect`).
`needs_reconnect` 는 사람이 다시 연결하기를 기다리는 열린 상태(`open`)다. 끝 상태에서 나가는 간선은
없다 — 해제한 team 의 새 연결은 새 줄이다.
"""

from __future__ import annotations

from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.slack.models import SlackInstallation

_S = SlackInstallation.Status

INSTALLATIONS = StateMachine(
    SlackInstallation,
    kinds={_S.CONNECTED: OPEN, _S.NEEDS_RECONNECT: OPEN, _S.DISCONNECTED: DONE},
    initial={_S.CONNECTED},
    edges={
        "mark_invalid": Edge({_S.CONNECTED}, _S.NEEDS_RECONNECT),
        "reconnect": Edge({_S.NEEDS_RECONNECT}, _S.CONNECTED),
        "disconnect": Edge({_S.CONNECTED, _S.NEEDS_RECONNECT}, _S.DISCONNECTED),
    },
)
