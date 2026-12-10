"""연결 전이표(spec/modules/mailbox.md 「데이터 모델」) — 표 모양은 벡터 `mailbox/transitions.json`.

`connected` ⇄ `needs_reconnect`, 둘 → `disconnected`(끝). 첫 연결은 `connected` 로만 시작한다.
"""

from __future__ import annotations

from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.mailbox.models import MailConnection

_S = MailConnection.Status

CONNECTIONS = StateMachine(
    MailConnection,
    # 다시 연결하면 돌아오는 상태라 끝 상태가 아니다(`open`). 끝은 `disconnected` 하나.
    kinds={_S.CONNECTED: OPEN, _S.NEEDS_RECONNECT: OPEN, _S.DISCONNECTED: DONE},
    initial={_S.CONNECTED},
    edges={
        # 공급자가 토큰·동의를 거부했다 — 사람이 다시 연결해야 한다.
        "mark_invalid": Edge({_S.CONNECTED}, _S.NEEDS_RECONNECT),
        "reconnect": Edge({_S.NEEDS_RECONNECT}, _S.CONNECTED),
        "disconnect": Edge({_S.CONNECTED, _S.NEEDS_RECONNECT}, _S.DISCONNECTED),
    },
)
