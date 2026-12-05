"""문의 전이표(spec/modules/inquiry.md 「상태」) — 표 모양은 벡터 `inquiry/transitions.json`.

상태 셋·간선 둘. 접수는 `open` 으로만 시작하고, `answer`·`close` 의 연결은 뒤 티켓(Q04)이 한다.
"""

from __future__ import annotations

from sandcorp_kit.core.transitions import DONE, OPEN, Edge, StateMachine
from sandcorp_kit.inquiry.models import Inquiry

_S = Inquiry.Status

INQUIRIES = StateMachine(
    Inquiry,
    kinds={_S.OPEN: OPEN, _S.ANSWERED: OPEN, _S.CLOSED: DONE},
    initial={_S.OPEN},
    # 앱 이전 가져오기(`imports.import_record`)가 이력 그대로 들여오는 처리 뒤 상태.
    imported={_S.ANSWERED, _S.CLOSED},
    edges={
        # 직원이 처리했다고 표시한다(메일이 나갔다는 뜻이 아니다).
        "answer": Edge({_S.OPEN}, _S.ANSWERED),
        # 더 처리하지 않는다 — 답한 뒤에도, 답하지 않고도(스팸·중복) 닫는다.
        "close": Edge({_S.OPEN, _S.ANSWERED}, _S.CLOSED),
    },
)


def can(status: str, edge: str) -> bool:
    """`status` 에서 `edge` 를 쓸 수 있나 — 순수 판단(DB 없음)."""
    return INQUIRIES.can(status, edge)
