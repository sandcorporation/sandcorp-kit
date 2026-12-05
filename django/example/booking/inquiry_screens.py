"""데모 문의함 화면 — 접수 폼(공개, honeypot 칸 포함)과 직원용 관리 목록.

화면은 얇은 껍데기다: 접수는 `POST /kit/inquiry/submit/`, 목록·처리·답장은 `/kit/inquiry/…`,
AI 초안은 `POST /api/kit-inquiries/<id>/draft`(`booking.inquiries.draft_kit_reply`), 이메일 없는
문의의 연락처 원문은 `…/<id>/contact`(`booking.inquiries.open_contact`)를 부른다.
규칙(봉인·한도·권한·열람 기록)은 모두 모듈이 지킨다.
"""

from __future__ import annotations

import json

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from booking import inquiries
from sandcorp_kit.ai.serialize import proposal_json
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.inquiry import conf
from sandcorp_kit.inquiry.models import SCOPE_READ
from sandcorp_kit.perm.check import current_principal, require_scope


@ensure_csrf_cookie
@require_GET
def inquiry_form(request: HttpRequest) -> HttpResponse:
    """접수 폼 — 로그인 없이 쓴다. honeypot 칸은 사람 눈에 보이지 않는다."""
    return render(
        request,
        "booking/inquiry_form.html",
        {
            "tenant": current_tenant().slug,
            "kinds": conf.kinds(),
            "honeypot": conf.honeypot_field(),
        },
    )


@ensure_csrf_cookie
@require_scope(SCOPE_READ)
@require_GET
def inquiry_admin(request: HttpRequest) -> HttpResponse:
    """직원용 목록 — 데이터는 화면의 스크립트가 `/kit/inquiry/` 로 읽는다."""
    return render(request, "booking/inquiry_admin.html", {"tenant": current_tenant().slug})


@require_POST
def kit_inquiry_contact(request: HttpRequest, inquiry_id: str) -> JsonResponse:
    """이메일이 없는 문의의 연락처 원문을 사유와 함께 연다 → 200 `{contact}`."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    reason = data.get("reason", "") if isinstance(data, dict) else ""
    text = inquiries.open_contact(current_principal(request), inquiry_id, reason=str(reason))
    return JsonResponse({"contact": text}, json_dumps_params={"ensure_ascii": False})


@require_POST
def kit_inquiry_draft(request: HttpRequest, inquiry_id: str) -> JsonResponse:
    """본문을 사유와 함께 열어 AI 답장 초안을 승인 큐에 올린다 → 201 제안."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        raise InvalidArgs("JSON 본문이 필요하다") from None
    reason = data.get("reason", "") if isinstance(data, dict) else ""
    proposal = inquiries.draft_kit_reply(current_principal(request), inquiry_id, reason=str(reason))
    return JsonResponse(
        proposal_json(proposal), status=201, json_dumps_params={"ensure_ascii": False}
    )
