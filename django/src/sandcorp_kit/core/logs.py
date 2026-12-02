"""`secret` 필드를 로그에서 지운다(spec/modules/core.md 「필드 공개」).

지울 이름은 설치된 모델의 `kit_fields` 에서 `secret=True` 인 필드 이름과 `password` 다.
로그 레코드의 `args`(사전·순서열, 안쪽까지)·`msg`(사전일 때)·`extra` 에서 그 이름의 값을
`***` 로 바꾼다. 형식 문자열 안에 값을 직접 넣은 문자열은 알아볼 수 없다 — 값은 인자로 넘긴다.

```python
LOGGING = {
    "filters": {"kit_secrets": {"()": "sandcorp_kit.core.logs.RedactSecrets"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["kit_secrets"]}},
}
```
"""

import logging
from collections.abc import Mapping
from functools import cache

from django.apps import apps

from sandcorp_kit.core.fields import KIT_FIELDS_ATTR, FieldRules, pii_kind, pii_policy

MASK = "***"
_ALWAYS = frozenset({"password"})


@cache
def secret_names() -> frozenset[str]:
    names = set(_ALWAYS)
    for model in apps.get_models():
        rules: FieldRules = getattr(model, KIT_FIELDS_ATTR, {})
        names.update(name for name, rule in rules.items() if rule.secret)
    return frozenset(names)


@cache
def pii_names() -> Mapping[str, str]:
    """개인정보 표시 필드 이름 → 종류. 종류 `name` 도 뺀다 — 이름은 로그·감사 메타·AI 입력 어디서나
    가린다(`name` 키가 흔해 개인정보 아닌 값까지 가려지는 것은 받아들이고, 개인정보 아닌 이름은
    `title`·`label` 같은 다른 키로 남긴다). 같은 이름이 다른 종류로 표시됐으면 `***`(종류 없음)."""
    found: dict[str, str | None] = {}
    for model in apps.get_models():
        for field in model._meta.concrete_fields:
            kind = pii_kind(model, field.name)
            if kind is None:
                continue
            found[field.name] = kind if found.get(field.name, kind) == kind else None
    return {name: kind or "" for name, kind in found.items()}


def _pii_value(kind: str, value: object) -> object:
    policy = pii_policy()
    if policy is None:
        return value
    return policy.mask(kind, value) if kind and isinstance(value, str) else MASK


def redact(value: object, names: frozenset[str] | None = None) -> object:
    """`value` 안의 사전에서 `names` 키의 값을 `***` 로 바꾼 사본. 다른 값은 그대로.

    `names` 를 안 주면 `secret` 이름에 더해 개인정보 표시 필드 이름(privacy 앱이 있을 때)의 값을
    종류별 마스킹으로 바꾼다."""
    default = names is None
    names = secret_names() if names is None else names
    pii = pii_names() if default and pii_policy() is not None else {}
    return _redact(value, names, pii)


def _redact(value: object, names: frozenset[str], pii: Mapping[str, str]) -> object:
    if isinstance(value, Mapping):
        return {
            k: MASK if k in names else _pii_value(pii[k], v) if k in pii else _redact(v, names, pii)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        items = [_redact(v, names, pii) for v in value]
        return tuple(items) if isinstance(value, tuple) else items
    return value


# `LogRecord` 의 고정 속성(`name`=로거 이름·`levelname`…). 개인정보 이름과 겹쳐도 가리지 않는다 —
# 가리는 것은 메시지 인자·`extra`·감사 메타의 키다.
_RECORD_FIELDS = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()
    | {"message", "asctime", "taskName"}
)


class RedactSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        names = secret_names()
        pii = pii_names() if pii_policy() is not None else {}
        if isinstance(record.msg, Mapping):
            record.msg = _redact(record.msg, names, pii)
        if record.args:
            record.args = _redact(record.args, names, pii)  # type: ignore[assignment]
        for key in names & record.__dict__.keys():
            setattr(record, key, MASK)
        for key in (pii.keys() & record.__dict__.keys()) - _RECORD_FIELDS:
            setattr(record, key, _pii_value(pii[key], record.__dict__[key]))
        return True
