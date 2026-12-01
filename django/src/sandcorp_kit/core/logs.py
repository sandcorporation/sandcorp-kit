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

from sandcorp_kit.core.fields import KIT_FIELDS_ATTR, FieldRules

MASK = "***"
_ALWAYS = frozenset({"password"})


@cache
def secret_names() -> frozenset[str]:
    names = set(_ALWAYS)
    for model in apps.get_models():
        rules: FieldRules = getattr(model, KIT_FIELDS_ATTR, {})
        names.update(name for name, rule in rules.items() if rule.secret)
    return frozenset(names)


def redact(value: object, names: frozenset[str] | None = None) -> object:
    """`value` 안의 사전에서 `names` 키의 값을 `***` 로 바꾼 사본. 다른 값은 그대로."""
    names = secret_names() if names is None else names
    if isinstance(value, Mapping):
        return {k: MASK if k in names else redact(v, names) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact(v, names) for v in value)  # check_adapters: allow — 목록·튜플
    return value


class RedactSecrets(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        names = secret_names()
        if isinstance(record.msg, Mapping):
            record.msg = redact(record.msg, names)
        if record.args:
            record.args = redact(record.args, names)  # type: ignore[assignment]
        for key in names & record.__dict__.keys():
            setattr(record, key, MASK)
        return True
