"""필드 공개 규칙(spec/modules/core.md 「필드 공개」).

규칙은 모델 필드에 붙는다. `ListSpec`·(뒤 티켓의) `ModelToolset`·`SheetSpec`·감사 직렬화가
같은 규칙을 읽는다.

```python
class Student(TenantScoped):
    phone = models.CharField(max_length=20)
    access_code_hash = models.CharField(max_length=128)

    kit_fields: ClassVar[FieldRules] = {
        "phone": FieldRule(read_scope="student.read_contact"),
        "access_code_hash": FieldRule(secret=True),
    }
```
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from django.db import models

from sandcorp_kit.core.scopes import has_scope

KIT_FIELDS_ATTR = "kit_fields"


@dataclass(frozen=True, slots=True)
class FieldRule:
    # 이 스코프가 없는 주체에게 필드를 내보내지 않고 검색·필터·정렬·집계에도 쓰지 않는다.
    read_scope: str | None = None
    # 누구에게도 내보내지 않는다. 목록 정의에 넣으면 정의 오류다.
    secret: bool = False

    def __post_init__(self) -> None:
        if self.secret and self.read_scope:
            raise ValueError("secret 필드에는 read_scope 를 두지 않는다(누구도 읽지 못한다)")


FieldRules = Mapping[str, FieldRule]

_OPEN = FieldRule()


def field_rule(model: type[models.Model], name: str) -> FieldRule:
    rules: FieldRules = getattr(model, KIT_FIELDS_ATTR, {})
    return rules.get(name, _OPEN)


def is_secret(model: type[models.Model], name: str) -> bool:
    return field_rule(model, name).secret


def can_read(model: type[models.Model], name: str, scopes: Iterable[str]) -> bool:
    """`scopes` 를 가진 주체가 `model.name` 을 읽을 수 있나. `secret` 은 언제나 아니다."""
    rule = field_rule(model, name)
    if rule.secret:
        return False
    return rule.read_scope is None or has_scope(scopes, rule.read_scope)
