"""요청 Schema 공용 도우미 — 객체 본문, 칸 오류 code, 모르는·반복 질의 키."""

from __future__ import annotations

from collections.abc import Collection
from typing import Annotated, Any, TypeVar

from django.http import HttpRequest
from ninja import Schema
from ninja.params import functions as param_functions
from pydantic import BeforeValidator, ValidationInfo, model_validator
from pydantic_core import PydanticCustomError

from sandcorp_kit.core.errors import InvalidFilter
from sandcorp_kit.core.listing import INVALID_QUERY_MESSAGE

NOT_OBJECT = "kit_not_object"
KIT_CODE = "kit_code"

Model = TypeVar("Model")


def field_error(code: str, message: str = "", *, at: str = "") -> PydanticCustomError:
    """validator 가 올리는 칸 오류 — 응답의 `fields` 에 `code` 가 그대로 실린다.

    `message` 가 있으면 응답 문장이 된다. `invalid_filter` 는 응답 code 도 그것이다.
    `at` 은 값 안의 칸 이름이다 — 자유 키 객체를 통째로 보는 validator 가 틀린 키를 가리킨다.
    """
    context = {"code": code, "message": message, "at": at}
    return PydanticCustomError(KIT_CODE, "{message}", context)


def _require_object(value: object) -> object:
    if not isinstance(value, dict):
        raise PydanticCustomError(NOT_OBJECT, "JSON 객체가 필요하다")
    return value


# `payload: JsonBody[XxxIn] = object_body()` — 빈 본문은 `{}`, 객체가 아니면 `invalid_args`.
# 기본값이 있는 본문 Schema 를 그냥 받으면 ninja 가 `[]`·`null` 을 조용히 통과시킨다.
JsonBody = Annotated[Model, BeforeValidator(_require_object)]


def object_body() -> Any:
    return param_functions.Body({}, validate_default=True)


def reject_unknown_query(request: HttpRequest, allowed: Collection[str]) -> None:
    """`allowed` 밖의 질의 키와 두 번 이상 온 키를 400 `invalid_filter` 로 거부한다."""
    bad = {
        key: ["invalid_filter"]
        for key in request.GET
        if key not in allowed or len(request.GET.getlist(key)) > 1
    }
    if bad:
        raise InvalidFilter(INVALID_QUERY_MESSAGE, fields=bad)


class KnownQuery(Schema):
    """모르는·반복 질의 키를 거부하는 Query Schema 의 바탕. 허용 키는 Schema 의 칸이다."""

    @model_validator(mode="before")
    @classmethod
    def _known_keys_only(cls, values: Any, info: ValidationInfo) -> Any:
        request = (info.context or {}).get("request")
        if request is not None:
            reject_unknown_query(
                request, {field.alias or name for name, field in cls.model_fields.items()}
            )
        return values
