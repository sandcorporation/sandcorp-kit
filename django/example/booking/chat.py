"""데모 채팅 — `POST /api/chat`. 하루 한도를 넘기면 429 + `Retry-After`(spec/modules/usage.md).

`@usage_limited("chat")` 가 HTTP 입구의 요청 수 규칙(`booking/usage.py` 의 `chat.tenant.day`)을
세고, 답한 뒤 앱이 `usage.record` 로 호출 하나를 일 버킷에 쌓는다(fake 모델 — 외부 호출 없음).
"""

from __future__ import annotations

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_POST

from booking.models import READ_BOOKING
from sandcorp_kit.perm.check import current_principal, require_scope
from sandcorp_kit.usage.guard import usage_limited
from sandcorp_kit.usage.service import Usage, record

CALL_TYPE = "chat"


@require_POST
@require_scope(READ_BOOKING)
@usage_limited(CALL_TYPE)
def chat(request: HttpRequest) -> JsonResponse:
    reply = "[fake] 안녕하세요"
    record(
        current_principal(request),
        call_type=CALL_TYPE,
        provider="fake",
        model="demo-small",
        usage=Usage(input=20, output=len(reply)),
    )
    return JsonResponse({"reply": reply}, json_dumps_params={"ensure_ascii": False})
