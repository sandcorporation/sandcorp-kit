"""문서·전자서명 HTTP 의 Schema 조각(`ninja` extra). `http`·`sign_http` 만 import 한다."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator, Field, ValidationInfo, WithJsonSchema

from sandcorp_kit.core.api import field_error
from sandcorp_kit.documents.models import Document, SignRequest

DateTime = Annotated[str, Field(json_schema_extra={"format": "date-time"})]
NullableDateTime = Annotated[
    str | None, WithJsonSchema({"type": ["string", "null"], "format": "date-time"})
]
ContactKind = Annotated[str, WithJsonSchema({"type": "string", "enum": ["email", "phone"]})]
DocumentStatus = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(Document.Status.values)})
]
SignStatus = Annotated[
    str, WithJsonSchema({"type": "string", "enum": list(SignRequest.Status.values)})
]


def _text(value: object, info: ValidationInfo) -> str:
    if not isinstance(value, str):
        raise field_error("required", f"{info.field_name} 이 필요하다")
    return value


def _filled(value: object, info: ValidationInfo) -> str:
    text = _text(value, info)
    if not text:
        raise field_error("required", f"{info.field_name} 이 필요하다")
    return text


# 비지 않은 글 — 없거나 글이 아니면 칸 code `required`. 기본값 `""` 과 `validate_default` 로 쓴다.
Filled = BeforeValidator(_filled)
# 빠져도 되는 글 — 글이 아니면(`null` 포함) 칸 code `required`.
Text = BeforeValidator(_text)


def string(**schema: Any) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", **schema})
