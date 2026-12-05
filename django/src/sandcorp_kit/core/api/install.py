"""`install(api)` — 키트 길의 오류를 core.yaml `Error` 로 답한다. 앱 길은 앱 처리기에 맡긴다."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db import connections
from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI
from ninja.errors import HttpError, ValidationError

from sandcorp_kit.core.api.inputs import KIT_CODE, NOT_OBJECT
from sandcorp_kit.core.apimarks import KIT_INSTALLED, KIT_REQUEST
from sandcorp_kit.core.errors import (
    InvalidArgs,
    InvalidFilter,
    KitError,
    as_kit_error,
    http_answer,
    http_config_answer,
)
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE

_PYDANTIC_CODES = {"missing": "required", "extra_forbidden": "not_allowed"}


def install(api: NinjaAPI) -> None:
    """키트 Router 를 붙이는 `NinjaAPI` 마다 한 번. 다시 불러도 겹쳐 감싸지 않는다.

    키트 길로 들어온 요청의 키트 오류·검증 오류·Django `ValidationError`·`Http404`·
    `PermissionDenied`·설정 오류를 답한다. 그 밖의 예외와 앱 길의 예외는 `api` 의 처리기
    (등록한 시점과 상관없이)로 간다. 빠뜨리면 시스템 점검 `kit_core.E191`.
    """
    if getattr(api, KIT_INSTALLED, False):
        return
    previous = api.on_exception

    def on_exception(request: HttpRequest, exc: Any) -> HttpResponse:
        if getattr(request, KIT_REQUEST, False):
            answered = kit_answer(request, exc)
            if answered is not None:
                return answered
        return previous(request, exc)

    api.on_exception = on_exception  # type: ignore[method-assign]
    setattr(api, KIT_INSTALLED, True)


def kit_answer(request: HttpRequest, exc: Exception) -> HttpResponse | None:
    """키트 길의 오류 응답. 다룰 수 없는 예외면 None.

    `ATOMIC_REQUESTS` 트랜잭션 안이면 응답을 만들지 않고 올린다 — Django 가 요청 트랜잭션을
    되돌린 뒤 `TenantMiddleware.process_exception` 이 답한다(뷰에서 삼키면 커밋된다).
    """
    if isinstance(exc, ImproperlyConfigured):
        if _in_request_transaction():
            raise exc
        return http_config_answer(request, exc)
    error: KitError | None
    if isinstance(exc, ValidationError):
        error = _invalid(exc.errors)
    elif isinstance(exc, HttpError) and exc.status_code == 400:  # JSON 이 아닌 본문
        error = InvalidArgs("JSON 본문이 필요하다")
    else:
        error = as_kit_error(exc)
    if error is None:
        return None
    if _in_request_transaction():
        raise error
    return http_answer(request, error)


def _in_request_transaction() -> bool:
    return any(
        c.settings_dict.get("ATOMIC_REQUESTS") and c.in_atomic_block
        for c in connections.all(initialized_only=True)
    )


def _invalid(found: Sequence[Mapping[str, Any]]) -> KitError:
    """ninja 검증 오류 → 400 `invalid_args`·`invalid_filter`(422 는 나가지 않는다).

    칸 code 는 `required`(없음)·`not_allowed`(모르는 칸)·`field_error` 로 정한 것, 그 밖 `invalid`.
    """
    fields: dict[str, list[str]] = {}
    message = ""
    body = False
    for item in found:
        if item["type"] == NOT_OBJECT:
            return InvalidArgs("JSON 객체가 필요하다")
        source, *names = item["loc"]
        if source == "body":
            body = True
            names = names[1:]  # 본문 인자 이름
        if item["type"] == KIT_CODE:
            code = str(item["ctx"]["code"])
            message = message or str(item["ctx"]["message"])
            if item["ctx"].get("at"):
                names = [*names, item["ctx"]["at"]]
        else:
            code = _PYDANTIC_CODES.get(item["type"], "invalid")
        codes = fields.setdefault(".".join(str(n) for n in names) or "__all__", [])
        if code not in codes:
            codes.append(code)
    if any("invalid_filter" in codes for codes in fields.values()):
        return InvalidFilter(message or INVALID_QUERY_MESSAGE, fields=fields)
    default = "요청 본문이 틀렸다" if body else "요청이 틀렸다"
    return InvalidArgs(message or default, fields=fields)
