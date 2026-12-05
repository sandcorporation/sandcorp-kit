"""호출 문맥과 범위 키 — 한 호출이 카운터 어느 행에 닿는지(spec/modules/usage.md 「범위」)."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field

from django.conf import settings

from sandcorp_kit.usage.rules import CALL_TYPE, MODEL, SUBJECT, TENANT, Rule

# 값이 없는 범위(주체 없음·모델 모름)의 키. 테넌트 범위의 키도 이것이다.
NONE_KEY = "-"
# `UsageCounter.scope_key` 는 200자다. 그보다 긴 값은 해시로 줄인다(헤더 값이 열을 넘지 않게).
KEY_MAX = 120


def digest(text: str) -> str:
    """값 원문을 카운터 행에 남기지 않는 키 — `SECRET_KEY` 로 키를 건 HMAC 앞 40자."""
    key = hashlib.sha256(b"sandcorp-kit:usage:key:" + settings.SECRET_KEY.encode()).digest()
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()[:40]


def shorten(value: str) -> str:
    return value if len(value) <= KEY_MAX else f"h:{digest(value)}"


@dataclass(frozen=True, slots=True)
class Call:
    """한도가 읽는 호출 하나 — 규칙의 `call_types`·`models` 가 보는 `call_type`·`model` 과,
    범위 키를 만드는 `subject`(`kind:id`, 없으면 빈 값)·`keys`(`limit_keys` 값)."""

    call_type: str
    model: str = ""
    subject: str = ""
    keys: Mapping[str, str] = field(default_factory=dict)


def scope_key(rule: Rule, call: Call) -> str | None:
    """규칙의 범위에서 이 호출이 닿는 카운터의 `scope_key`. `key:` 범위의 값이 빠졌으면 `None`."""
    scope = rule.scope
    if scope == TENANT:
        return NONE_KEY
    if scope == SUBJECT:
        return shorten(call.subject) if call.subject else NONE_KEY
    if scope == CALL_TYPE:
        return shorten(call.call_type)
    if scope == MODEL:
        return shorten(call.model) if call.model else NONE_KEY
    name = rule.key_name
    value = None if name is None else call.keys.get(name)
    return shorten(value) if value else None
