"""입구 인자 검사 — `record`·`check`·`reserve` 가 같이 쓴다(spec/modules/usage.md)."""

from __future__ import annotations

from datetime import datetime

from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage.models import CALL_TYPE_MAX, MODEL_MAX, SUBJECT_MAX


def guard(principal: Principal) -> None:
    """주체가 문맥 테넌트의 것이 아니면 거절한다."""
    if principal.tenant_id is not None and principal.tenant_id != current_tenant().pk:
        raise NotPermitted("다른 테넌트의 주체로는 쓸 수 없다")


def invalid(field: str, code: str, message: str) -> InvalidArgs:
    return InvalidArgs(message, fields={field: [code]})


def check_names(call_type: str, model: str, name: str, subject: str) -> None:
    """`call_type`·`model`(`provider:` 붙인 이름 `name`)·`subject` 길이."""
    if not call_type or len(call_type) > CALL_TYPE_MAX:
        raise invalid("call_type", "invalid", f"call_type 은 1–{CALL_TYPE_MAX}자")
    if not model or len(name) > MODEL_MAX:
        raise invalid("model", "invalid", f"model 은 1–{MODEL_MAX}자")
    if len(subject) > SUBJECT_MAX:
        raise invalid("subject", "invalid", f"subject 는 {SUBJECT_MAX}자까지")


def check_moment(at: datetime) -> None:
    if at.tzinfo is None:
        raise invalid("at", "invalid", "at 은 시간대가 있는 시각")
