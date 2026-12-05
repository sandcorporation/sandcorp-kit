"""답장 메일 발송 상태(`reply_status`) — 저장하지 않는 파생 칸.

`reply_message_id` 가 가리키는 notify `Message` 의 상태에서 읽는다(spec/modules/inquiry.md
「답장」). `answered` 는 직원이 처리했다고 표시한 상태일 뿐 메일이 나갔다는 뜻이 아니다 —
이 칸이 그것을 가른다.

notify 앱이 없어도 이 모듈은 import 된다(`Message` 는 부를 때 읽는다).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from django.db import models
from django.db.models import Q

NONE = "none"  # 메일 없음(`answer` 만 됐거나 아직 답장 전)
PENDING = "pending"  # 대기 — queued·sending
SENT = "sent"  # 발송됨 — accepted·delivered
FAILED = "failed"  # 실패 — failed·cancelled (새 키로 재전송할 수 있다)
NEEDS_CHECK = "needs_check"  # 확인 필요 — unknown (사람이 보냈는지 가린다)

ALL = (NONE, PENDING, SENT, FAILED, NEEDS_CHECK)

# notify `Message.Status` 값 → 답장 상태.
_BY_MESSAGE = {
    "queued": PENDING,
    "sending": PENDING,
    "accepted": SENT,
    "delivered": SENT,
    "failed": FAILED,
    "cancelled": FAILED,
    "unknown": NEEDS_CHECK,
}


def of(message_status: str | None) -> str:
    """연결 Message 의 상태 → `reply_status`. Message 가 없으면 `none`."""
    return NONE if message_status is None else _BY_MESSAGE.get(message_status, NEEDS_CHECK)


def _message_model() -> type[models.Model]:
    from django.apps import apps

    return apps.get_model("kit_notify", "Message")


def condition(values: Sequence[str]) -> Q:
    """`reply_status` 가 `values` 중 하나인 문의의 조건(관리 목록·admin 필터)."""
    from django.apps import apps

    found = Q(pk__in=[])
    for value in values:
        if value == NONE:
            found |= Q(reply_message_id__isnull=True)
        elif apps.is_installed("sandcorp_kit.notify"):
            states = [s for s, mapped in _BY_MESSAGE.items() if mapped == value]
            model = _message_model()
            found |= Q(
                reply_message_id__in=model._default_manager.filter(status__in=states).values("pk")
            )
    return found


def by_message(ids: Iterable[int | None]) -> dict[int, str]:
    """Message id → `reply_status`(한 번의 조회). 모르는 id 는 빠진다."""
    from django.apps import apps

    wanted = {i for i in ids if i is not None}
    if not wanted or not apps.is_installed("sandcorp_kit.notify"):
        return {}
    rows = _message_model()._default_manager.filter(pk__in=wanted).values_list("pk", "status")
    return {pk: of(status) for pk, status in rows}
