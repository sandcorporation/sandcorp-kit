"""`EncryptedField`·`BlindIndexField`(spec/modules/privacy.md 「암호화」).

```python
class Student(TenantScoped):
    guardian_phone = EncryptedField(blank=True, default="")
    guardian_phone_idx = BlindIndexField("guardian_phone", normalizer="digits")
```

- `EncryptedField` — 저장 때 AES-256-GCM 으로 봉인, 읽을 때 푼다(`core.crypto`). 봉인은 매번 다른
  값이라 `exact`·`icontains` 같은 조회를 못 한다 — **정확히 일치** 검색은 짝이 되는
  `BlindIndexField`(HMAC 블라인드 인덱스)로, `blind_q` 로 묻는다. 빈 문자열은 봉인하지 않는다
  (`db_default=""` 로 열을 더할 수 있게). `봉인되지 않은 옛 값`은 그대로 읽히고, 다음 저장이나
  `kit_privacy rotate` 가 봉인한다.
- `BlindIndexField` — 원본 필드의 정규화한 값의 HMAC. 저장(`save`·`bulk_create`)할 때 계산한다.
  `QuerySet.update()`·`bulk_update()` 로 원본만 바꾸면 인덱스가 어긋난다 — `kit_privacy reindex`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import models
from django.db.models import Q

from sandcorp_kit.core import crypto

if TYPE_CHECKING:
    _TextBase = models.TextField[str, str]
    _CharBase = models.CharField[str, str]
else:
    _TextBase = models.TextField
    _CharBase = models.CharField

BLIND_MAX_LENGTH = 100
NORMALIZERS: dict[str, Callable[[str], str]] = {
    "exact": lambda v: v.strip(),
    "casefold": lambda v: v.strip().casefold(),
    "digits": lambda v: re.sub(r"\D", "", v),
    "email": lambda v: v.strip().lower(),
}


class EncryptedField(_TextBase):
    description = "AES-256-GCM 으로 봉인해 저장하는 글"

    def aad(self) -> str:
        return f"{self.model._meta.label_lower}.{self.name}"

    def get_internal_type(self) -> str:
        return "TextField"

    def deconstruct(self) -> tuple[str, str, Sequence[object], dict[str, object]]:
        name, _, args, kwargs = super().deconstruct()
        return name, "sandcorp_kit.core.encfields.EncryptedField", args, kwargs

    def from_db_value(
        self, value: str | None, expression: object, connection: object
    ) -> str | None:
        if value is None or not crypto.is_sealed(value):
            return value  # 봉인 전의 옛 값 — 다음 저장·재암호화가 봉인한다
        return crypto.unseal(value, self.aad())

    def get_prep_value(self, value: object) -> str | None:
        value = super().get_prep_value(value)
        if value is None or value == "":
            return value
        return crypto.seal(str(value), self.aad())

    def to_python(self, value: object) -> str | None:
        """직렬화 파일(`dumpdata`)의 봉인된 값은 풀어서 받는다 — 다시 봉인하면 이중이 된다."""
        if isinstance(value, str) and crypto.is_sealed(value):
            return crypto.unseal(value, self.aad())
        return None if value is None else str(value)

    def value_to_string(self, obj: models.Model) -> str:
        """직렬화(`dumpdata`)에는 봉인한 값을 싣는다 — 평문이 파일로 나가지 않는다."""
        plain = self.value_from_object(obj)
        return crypto.seal(str(plain), self.aad()) if plain else ""

    def get_lookup(self, lookup_name: str) -> type | None:
        if lookup_name != "isnull":
            raise FieldError(
                f"{self.model._meta.label}.{self.name} 는 봉인한 열이다 — `{lookup_name}` 조회 "
                "대신 짝이 되는 블라인드 인덱스(`blind_q`)로 정확히 일치만 찾는다"
            )
        return super().get_lookup(lookup_name)

    def get_transform(self, lookup_name: str) -> None:
        return None


class BlindIndexField(_CharBase):
    """`source` 필드 값의 블라인드 인덱스 — 정확히 일치 검색용."""

    def __init__(self, source: str, *, normalizer: str = "exact", **kwargs: object) -> None:
        if normalizer not in NORMALIZERS:
            raise ValueError(f"모르는 정규화 {normalizer!r} — {', '.join(NORMALIZERS)}")
        self.source = source
        self.normalizer = normalizer
        kwargs.setdefault("max_length", BLIND_MAX_LENGTH)
        kwargs.setdefault("editable", False)
        kwargs.setdefault("db_index", True)
        kwargs.setdefault("default", "")
        kwargs.setdefault("db_default", "")
        super().__init__(**kwargs)  # type: ignore[arg-type]

    def deconstruct(self) -> tuple[str, str, Sequence[object], dict[str, object]]:
        name, _, args, kwargs = super().deconstruct()
        kwargs["source"] = self.source
        if self.normalizer != "exact":
            kwargs["normalizer"] = self.normalizer
        for key, value in (("editable", False), ("db_index", True)):
            if kwargs.get(key) == value:
                kwargs.pop(key)
        if kwargs.get("max_length") == BLIND_MAX_LENGTH:
            kwargs.pop("max_length")
        if kwargs.get("default") == "":
            kwargs.pop("default")
        if kwargs.get("db_default") == "":
            kwargs.pop("db_default")
        return name, "sandcorp_kit.core.encfields.BlindIndexField", args, kwargs

    def aad(self) -> str:
        return f"{self.model._meta.label_lower}.{self.source}"

    def index_for(self, value: object) -> str:
        """값의 인덱스 — 빈 값은 인덱스가 없다(`""`)."""
        if value is None or value == "":
            return ""
        normalized = NORMALIZERS[self.normalizer](str(value))
        return crypto.blind_digest(self.aad(), normalized) if normalized else ""

    def pre_save(self, model_instance: models.Model, add: bool) -> str:
        value = self.index_for(getattr(model_instance, self.source, None))
        setattr(
            model_instance, self.attname, value
        )  # transitions: not-target KeyRecord — 인덱스 열 쓰기, 상태 열이 아니다
        return value


def blind_field(model: type[models.Model], source: str) -> BlindIndexField | None:
    """`source` 필드의 블라인드 인덱스 짝. 없으면 None."""
    for found in model._meta.concrete_fields:
        if isinstance(found, BlindIndexField) and found.source == source:
            return found
    return None


def is_encrypted(model: type[models.Model], name: str) -> bool:
    try:
        return isinstance(model._meta.get_field(name), EncryptedField)
    except FieldDoesNotExist:
        return False


def blind_q(model: type[models.Model], source: str, value: object, prefix: str = "") -> Q:
    """`source` 가 `value` 와 정확히 같은 행을 찾는 조건(짝 인덱스로). 짝이 없으면 FieldError.

    빈 값은 인덱스가 없으므로 아무 행도 맞지 않는다."""
    companion = blind_field(model, source)
    if companion is None:
        raise FieldError(f"{model._meta.label}.{source} 에는 블라인드 인덱스 짝이 없다")
    digest = companion.index_for(value)
    if not digest:
        return Q(pk__in=[])
    return Q(**{f"{prefix}{companion.name}": digest})
