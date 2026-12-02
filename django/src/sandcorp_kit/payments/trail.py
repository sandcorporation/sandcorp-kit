"""결제·환불·정산의 업무 감사(`audit.record_change`) 한 자리.

이벤트(`emit`)는 감사를 대신하지 않는다 — 누가·언제 환불을 요청했고 누가 마감·조정했는지는 감사
사슬이
말한다. 서비스 함수가 업무 쓰기와 **같은 트랜잭션**에서 부르므로 HTTP·MCP·관리 명령·주기 작업·웹훅이
같은 기록을 남긴다(행위자는 감사 문맥이 정한다 — 요청 밖은 `system`). PG 거래 id·영수증·카드 정보·
환불 사유 원문은 넣지 않는다. 감사 앱이 없는 구성에서는 건너뛴다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.apps import apps

from sandcorp_kit.core.principal import Principal

if TYPE_CHECKING:
    from sandcorp_kit.audit.record import JSONValue

Pair = tuple[object, object]


def by(principal: Principal) -> dict[str, object]:
    """요청 주체 표지 — 감사 문맥이 없는 입구(관리 화면 래퍼 등)에서도 누가 했는지 남긴다."""
    return {"by": principal.user_id or principal.sub}


def record(
    action: str,
    *,
    target_type: str,
    target_id: object,
    changes: dict[str, Pair],
    meta: dict[str, object] | None = None,
) -> None:
    if not apps.is_installed("sandcorp_kit.audit"):
        return
    from sandcorp_kit.audit.record import record_change

    shown: dict[str, tuple[JSONValue, JSONValue]] = {
        name: (_json(before), _json(after)) for name, (before, after) in changes.items()
    }
    record_change(action, target_type=target_type, target_id=target_id, changes=shown, meta=meta)


def _json(value: object) -> JSONValue:
    from sandcorp_kit.audit.record import jsonable

    return jsonable(value)
