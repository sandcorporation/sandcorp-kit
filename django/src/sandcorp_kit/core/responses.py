"""JSON 응답 — 한글을 그대로(`ensure_ascii=False`). 목록 본문도 받는다(`safe=False`)."""

from __future__ import annotations

from django.http import JsonResponse


def json_response(body: object, status: int = 200) -> JsonResponse:
    return JsonResponse(body, status=status, safe=False, json_dumps_params={"ensure_ascii": False})
