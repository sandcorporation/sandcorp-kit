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
- `on_failure="unreadable"` — 풀 수 없는 값(키 없음·태그·AAD 불일치)을 읽을 때
  `DecryptionFailed` 대신 `Unreadable` 값을 돌려준다(기본 `"raise"` 는 그대로). `Unreadable` 은
  원본 암호문을 들고 있어
  저장(`get_prep_value`)·직렬화(`value_to_string`)·역직렬화(`to_python`)가 암호문을 그대로 보존한다.
  표지 `[unreadable]` 은 출력 어댑터(목록·API·엑셀)에서만 나온다.
- `BlindIndexField` — 원본 필드의 정규화한 값의 HMAC. 저장(`save`·`bulk_create`)할 때 계산한다.
  `QuerySet.update()`·`bulk_update()` 로 원본만 바꾸면 인덱스가 어긋난다 — `kit_privacy reindex`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Literal

from django import forms
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import models
from django.db.models import Q
from django.db.models.signals import post_init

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


UNREADABLE_MARKER = "[unreadable]"
RAISE = "raise"
UNREADABLE = "unreadable"
OnFailure = Literal["raise", "unreadable"]
LOG = logging.getLogger("sandcorp_kit.privacy")
_LOG_ROWS = 20


class Unreadable:
    """풀 수 없는 봉인 값 — 원본 암호문을 들고 있어 다시 저장해도 그대로 쓰인다.

    거짓 값이고 `repr` 에는 키 id 만 나간다. `str()` 은 표지 `[unreadable]` 이라 어디로 흘러가도
    암호문이 나가지 않는다(JSON 직렬화는 `TypeError`). 직렬화(`value_to_string`)와 저장
    (`get_prep_value`)만 `raw` 를 읽는다.
    """

    __slots__ = ("raw",)

    def __init__(self, raw: str) -> None:
        self.raw = raw

    @property
    def key_id(self) -> str:
        return crypto.key_id_of(self.raw) or ""

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f"Unreadable(key={self.key_id!r})"

    def __str__(self) -> str:
        return UNREADABLE_MARKER

    def __format__(self, spec: str) -> str:
        return format(UNREADABLE_MARKER, spec)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Unreadable) and other.raw == self.raw

    def __hash__(self) -> int:
        return hash(self.raw)


def shown(value: object) -> object:
    """출력 어댑터용 — `Unreadable` 은 표지 글자로, 나머지는 그대로."""
    return UNREADABLE_MARKER if isinstance(value, Unreadable) else value


_Seen = dict[tuple[str, str], list[str]]
_scope: ContextVar[_Seen | None] = ContextVar("sandcorp_kit_unreadable_scope", default=None)


def _flush(seen: _Seen) -> None:
    for (column, kid), rows in seen.items():
        more = f" 외 {len(rows) - _LOG_ROWS}건" if len(rows) > _LOG_ROWS else ""
        LOG.warning(
            "복호 실패 — 풀 수 없는 봉인 값: %s 키 %s 행 %s%s",
            column,
            kid,
            ",".join(rows[:_LOG_ROWS]),
            more,
        )


@contextmanager
def unreadable_scope() -> Iterator[None]:
    """요청(작업) 하나 — 안에서 본 풀 수 없는 값을 모아 끝에서 운영 로그 한 번(열·키·행 id 만)."""
    if _scope.get() is not None:
        yield
        return
    seen: _Seen = {}
    token = _scope.set(seen)
    try:
        yield
    finally:
        _scope.reset(token)
        _flush(seen)


def report_unreadable(column: str, kid: str, row_id: object) -> None:
    """풀 수 없는 값을 봤다 — 열 `<앱>.<모델>.<필드>`·키 id·행 id 를 기록한다(같은 행은 한 번)."""
    seen = _scope.get()
    row = str(row_id)
    if seen is None:
        _flush({(column, kid): [row]})
        return
    rows = seen.setdefault((column, kid), [])
    if row not in rows:
        rows.append(row)


def _scan(sender: type[models.Model], instance: models.Model, **kwargs: object) -> None:
    """`post_init` — 막 읽은 행에 풀 수 없는 값이 있으면 보고한다(행 id 가 여기서 안다)."""
    for item in sender._meta.concrete_fields:
        if isinstance(item, EncryptedField) and item.on_failure == UNREADABLE:
            value = instance.__dict__.get(item.attname)
            if isinstance(value, Unreadable):
                report_unreadable(
                    f"{sender._meta.label_lower}.{item.name}", value.key_id, instance.pk
                )


class _SealedFormField(forms.CharField):
    """폼 칸 — 풀 수 없는 값은 비어 보이고(암호문·표지가 입력칸에 안 나간다) 안 바뀐 것으로 본다."""

    def prepare_value(self, value: object) -> object:
        return "" if isinstance(value, Unreadable) else super().prepare_value(value)

    def has_changed(self, initial: object, data: object) -> bool:
        if isinstance(initial, Unreadable):
            initial = ""
        return super().has_changed(initial, data)


class EncryptedField(_TextBase):
    description = "AES-256-GCM 으로 봉인해 저장하는 글"

    def __init__(self, *args: object, on_failure: OnFailure = "raise", **kwargs: object) -> None:
        if on_failure not in (RAISE, UNREADABLE):
            raise ValueError(f'on_failure 는 "raise" 나 "unreadable" 이다: {on_failure!r}')
        self.on_failure = on_failure
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    def contribute_to_class(
        self, cls: type[models.Model], name: str, private_only: bool = False
    ) -> None:
        super().contribute_to_class(cls, name, private_only)
        if self.on_failure == UNREADABLE and not cls._meta.abstract:
            post_init.connect(_scan, sender=cls)

    def aad(self) -> str:
        return f"{self.model._meta.label_lower}.{self.name}"

    def _unseal(self, value: str) -> str | Unreadable:
        try:
            return crypto.unseal(value, self.aad())
        except crypto.DecryptionFailed:
            if self.on_failure == UNREADABLE:
                return Unreadable(value)
            raise

    def get_internal_type(self) -> str:
        return "TextField"

    def deconstruct(self) -> tuple[str, str, Sequence[object], dict[str, object]]:
        name, _, args, kwargs = super().deconstruct()
        if self.on_failure != RAISE:
            kwargs["on_failure"] = self.on_failure
        return name, "sandcorp_kit.core.encfields.EncryptedField", args, kwargs

    def from_db_value(
        self, value: str | None, expression: object, connection: object
    ) -> str | Unreadable | None:
        if value is None or not crypto.is_envelope(value):
            return value  # 봉인 전의 옛 값 — 다음 저장·재암호화가 봉인한다
        return self._unseal(value)

    def get_prep_value(self, value: object) -> str | None:
        if isinstance(value, Unreadable):
            return value.raw  # 원본 암호문 그대로 — 다시 봉인하지 않고 잃지도 않는다
        value = models.Field.get_prep_value(self, value)
        if value is None:
            return None
        plain = str(value)
        # 앱이 넣는 값은 접두어와 무관하게 늘 평문이다 — `enc1:` 로 시작해도 암호문으로 보지 않는다.
        # 이미 봉인된 값은 문자열이 아니라 `Unreadable`(위)로만 온다.
        return plain if plain == "" else crypto.seal(plain, self.aad())

    def to_python(self, value: object) -> str | Unreadable | None:
        """직렬화 파일(`dumpdata`)의 봉인된 값은 풀어서 받는다 — 다시 봉인하면 이중이 된다.

        `unreadable` 열은 풀 수 없는 봉투를 오류 없이 `Unreadable`(원본 암호문)로 받는다."""
        if isinstance(value, Unreadable):
            return value
        if isinstance(value, str) and crypto.is_envelope(value):
            return self._unseal(value)
        return None if value is None else str(value)

    def clean(self, value: object, model_instance: models.Model | None) -> object:
        """폼·`full_clean` 의 값은 사람이 넣은 평문이다 — `to_python` 의 파일 풀기를 안 거친다."""
        if isinstance(value, str):
            self.validate(value, model_instance)
            self.run_validators(value)
            return value
        return super().clean(value, model_instance)

    def value_to_string(self, obj: models.Model) -> str:
        """직렬화(`dumpdata`)에는 봉인한 값을 싣는다 — 평문이 파일로 나가지 않는다.
        풀 수 없는 값은 원본 암호문을 그대로 싣는다(표지를 싣지 않는다)."""
        plain = self.value_from_object(obj)
        if isinstance(plain, Unreadable):
            return plain.raw
        return crypto.seal(str(plain), self.aad()) if plain else ""

    def save_form_data(self, instance: models.Model, data: object) -> None:
        """폼 저장 — 풀 수 없는 값은 빈 칸으로 덮어쓰지 않는다. 새 값을 적으면 정상 봉인."""
        if isinstance(getattr(instance, self.attname, None), Unreadable) and data in (None, ""):
            return
        super().save_form_data(instance, data)

    def formfield(self, **kwargs: object) -> forms.Field | None:
        kwargs.setdefault("form_class", _SealedFormField)
        kwargs.setdefault("widget", forms.Textarea)
        return super().formfield(**kwargs)  # type: ignore[arg-type]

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
        if value is None or value == "" or isinstance(value, Unreadable):
            return ""
        normalized = NORMALIZERS[self.normalizer](str(value))
        return crypto.blind_digest(self.aad(), normalized) if normalized else ""

    def pre_save(self, model_instance: models.Model, add: bool) -> str:
        source = getattr(model_instance, self.source, None)
        if isinstance(
            source, Unreadable
        ):  # 원본을 모른다 — 저장된 인덱스를 다시 계산하지 않고 둔다
            return str(getattr(model_instance, self.attname) or "")
        value = self.index_for(source)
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
