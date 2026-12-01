"""전화번호 값 객체(M0.2 ⑥) — 번호를 다루는 함수는 이 파일 하나다.

바깥 입력은 `parse`(문법 → 국가 앞머리 → 국내 번호 계획), 저장 값은 `from_canonical`(E.164·
`tel:<숫자>;phone-context=+82` 만)로 읽는다. 받을 수 있는 종류는 파서가 아니라 채널 정책이 정한다
(`accept_kind`). 벡터 `spec/vectors/core/phone.json`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from django import forms
from django.core.exceptions import ValidationError
from django.db import models

from sandcorp_kit.core.errors import Rejected

Kind = Literal["mobile", "landline", "voip", "representative", "safe", "international"]
Reason = Literal["empty", "chars", "length", "prefix", "multiple", "not_mobile"]

_MULTIPLE: Final = re.compile(r"[,;/|\n\r]")
_ALLOWED: Final = re.compile(r"[0-9+\-.() ]+")
_SEPARATORS: Final = frozenset(" -.")
_TEL: Final = re.compile(r"tel:([0-9]{4,15});phone-context=\+82")
_LEGACY: Final = ("011", "016", "017", "018", "019")
_REGION: Final = re.compile(r"0[3-6][1-5]")
_SAFE: Final = re.compile(r"050[2-8]")
_REPRESENTATIVE: Final = ("15", "16", "18")
# ITU-T E.164 나라 번호 중 한·두 자리(나머지는 세 자리) — 국제 번호를 `formatted()` 로 띄어 쓸 때만.
_CC1: Final = frozenset({"1", "7"})
_CC2: Final = frozenset(
    [
        "20",
        "27",
        "30",
        "31",
        "32",
        "33",
        "34",
        "36",
        "39",
        "40",
        "41",
        "43",
        "44",
        "45",
        "46",
        "47",
        "48",
        "49",
        "51",
        "52",
        "53",
        "54",
        "55",
        "56",
        "57",
        "58",
        "60",
        "61",
        "62",
        "63",
        "64",
        "65",
        "66",
        "81",
        "82",
        "84",
        "86",
        "90",
        "91",
        "92",
        "93",
        "94",
        "95",
        "98",
    ]
)


class InvalidPhone(Rejected):
    """전화번호로 읽을 수 없다(`reason` ∈ empty·chars·length·prefix·multiple·not_mobile)."""

    code = "invalid_phone"

    def __init__(self, reason: Reason, message: str = "", *, kind: str = "") -> None:
        extra = {"reason": reason} | ({"kind": kind} if kind else {})
        super().__init__(message or f"전화번호가 아니다({reason})", extra=extra)
        self.reason: Reason = reason


@dataclass(frozen=True, slots=True)
class PhoneNumber:
    """읽은 번호. `digits` 는 국내면 앞 0 을 포함한 국내 번호, 국제면 나라 번호부터의 숫자."""

    digits: str
    kind: Kind
    legacy: bool = False

    @property
    def canonical(self) -> str:
        if self.kind == "international":
            return f"+{self.digits}"
        if self.kind == "representative":
            return f"tel:{self.digits};phone-context=+82"
        return f"+82{self.digits[1:]}"

    @property
    def accept_kind(self) -> str:
        """채널 정책(`NOTIFY.ACCEPT_KINDS`)이 쓰는 이름 — 옛 휴대는 `mobile_legacy`."""
        return "mobile_legacy" if self.legacy else self.kind

    def national(self) -> str:
        """대행사로 보내는 모양(`01012345678`). 나라 밖 번호는 `canonical`."""
        return self.canonical if self.kind == "international" else self.digits

    def formatted(self) -> str:
        sep = " " if self.kind == "international" else "-"
        return sep.join(self._chunks())

    def masked(self) -> str:
        """가운데 덩이를 `*` 로(`010-****-5678`). 두 덩이면 앞 덩이, 국제는 뒤 4자리만."""
        chunks = self._chunks()
        if self.kind == "international":
            rest = chunks[1]
            return f"{chunks[0]} {'*' * (len(rest) - 4)}{rest[-4:]}"
        if len(chunks) == 2:
            return f"{'*' * len(chunks[0])}-{chunks[1]}"
        return "-".join([chunks[0], *("*" * len(c) for c in chunks[1:-1]), chunks[-1]])

    def _chunks(self) -> list[str]:
        d = self.digits
        if self.kind == "international":
            size = 1 if d[:1] in _CC1 else 2 if d[:2] in _CC2 else 3
            return [f"+{d[:size]}", d[size:]]
        if self.kind == "representative":
            return [d[:4], d[4:]]
        head = 2 if d.startswith("02") else 4 if self.kind == "safe" else 3
        return [d[:head], d[head:-4], d[-4:]]

    def __str__(self) -> str:
        return self.canonical

    @classmethod
    def from_canonical(cls, value: str) -> PhoneNumber:
        """저장 표현만 받는다 — `+` 로 시작하는 E.164 와 `tel:<숫자>;phone-context=+82`."""
        found = _TEL.fullmatch(value)
        if found is not None:
            return _national(found.group(1))
        if not re.fullmatch(r"\+[0-9]{8,15}", value):
            raise InvalidPhone("chars", "저장 표현(E.164·tel:)이 아니다")
        return _international(value[1:])


@dataclass(frozen=True, slots=True)
class RawPhone:
    """파싱되지 않는 옛 값(마이그레이션이 남긴 원문). 원문과 `masked()` 만 쓴다."""

    raw: str

    def masked(self) -> str:
        """뒤 4자리만 남기고 모두 `*`."""
        return "*" * max(len(self.raw) - 4, 0) + self.raw[-4:]

    def __str__(self) -> str:
        return self.raw


def parse(value: str) -> PhoneNumber:
    """바깥 입력 하나를 읽는다. 틀리면 `InvalidPhone`."""
    text = value.strip(" ")
    if not text:
        raise InvalidPhone("empty", "전화번호가 비었다")
    if _MULTIPLE.search(text):
        raise InvalidPhone("multiple", "번호가 여럿이다")
    if not _ALLOWED.fullmatch(text):
        raise InvalidPhone("chars", "전화번호에 쓸 수 없는 글자가 있다")
    plus = text.startswith("+")
    if "+" in text[1:]:
        raise InvalidPhone("chars", "+ 는 맨 앞에 하나만")
    chunks = _chunks(text[1:] if plus else text, plus=plus)
    if plus:
        if len(chunks) > 5:
            raise InvalidPhone("multiple", "번호가 여럿이다")
        return _international("".join(chunks))
    first = chunks[0] if len(chunks) > 1 and chunks[0] in ("82", "0082") else ""
    limit = 4 if first else 3
    if len(chunks) > limit or sum(1 for c in chunks if len(c) >= 8) > 1:
        raise InvalidPhone("multiple", "번호가 여럿이다")
    digits = "".join(chunks)
    if digits.startswith("0082"):
        return _national(_zero(digits[4:]))
    if digits.startswith("82"):
        try:
            return _national(_zero(digits[2:]))
        except InvalidPhone:
            pass  # 뒤가 국내 번호가 아니면 82 는 나라 번호가 아니다
    return _national(digits)


def _chunks(text: str, *, plus: bool) -> list[str]:
    """괄호(한 쌍, 첫 숫자 덩이만)를 풀고 구분자 하나씩으로 나뉜 숫자 덩이를 돌려준다."""
    if text.count("(") != text.count(")") or text.count("(") > 1:
        raise InvalidPhone("chars", "괄호가 맞지 않다")
    if "(" in text:
        start, end = text.index("("), text.index(")")
        inside = text[start + 1 : end]
        before = re.findall(r"[0-9]+", text[:start])
        if not inside.isdigit() or len(before) != (1 if plus else 0):
            raise InvalidPhone("chars", "괄호는 첫 숫자 덩이만 감싼다")
        if before and text[start - 1] != " ":
            raise InvalidPhone("chars", "괄호 앞에는 구분자가 있어야 한다")
        after = text[end + 1 : end + 2]
        joint = "" if after == "" or after in _SEPARATORS else " "
        text = text[:start] + inside + joint + text[end + 1 :]
    pieces = re.split(r"([ .\-])", text)
    chunks = pieces[::2]
    if any(not c for c in chunks):  # 앞뒤 구분자·구분자 연속·`+` 뒤 구분자
        raise InvalidPhone("chars", "구분자는 숫자 사이에 하나씩만")
    return chunks


def _zero(rest: str) -> str:
    return rest if rest.startswith("0") else f"0{rest}"


def _international(digits: str) -> PhoneNumber:
    if digits.startswith("82"):
        return _national(_zero(digits[2:]))
    if not 8 <= len(digits) <= 15:
        raise InvalidPhone("length", "국제 번호는 8–15자리다")
    if digits.startswith("0"):
        raise InvalidPhone("prefix", "나라 번호는 0 으로 시작하지 않는다")
    return PhoneNumber(digits, "international")


def _national(d: str) -> PhoneNumber:
    """국내 번호 계획 — 앞자리로 종류를 정하고 길이를 본다."""
    rule: tuple[Kind, tuple[int, ...], bool] | None = None
    if d.startswith("010"):
        rule = ("mobile", (11,), False)
    elif d.startswith(_LEGACY):
        rule = ("mobile", (10, 11), True)
    elif d.startswith("02"):
        rule = ("landline", (9, 10), False)
    elif _REGION.match(d):
        rule = ("landline", (10, 11), False)
    elif d.startswith("070"):
        rule = ("voip", (11,), False)
    elif _SAFE.match(d):
        rule = ("safe", (11, 12), False)
    elif d.startswith("1"):
        if len(d) != 8:
            raise InvalidPhone("length", "대표 번호는 8자리다")
        if not d.startswith(_REPRESENTATIVE):
            raise InvalidPhone("prefix", "모르는 대표 번호 앞자리")
        rule = ("representative", (8,), False)
    if rule is None:
        raise InvalidPhone("prefix", "모르는 번호 앞자리")
    kind, lengths, legacy = rule
    if len(d) not in lengths:
        raise InvalidPhone("length", "자릿수가 맞지 않다")
    return PhoneNumber(d, kind, legacy)


# --- 모델 필드 ---

Stored = PhoneNumber | RawPhone


def read(value: str) -> PhoneNumber:
    """바깥 문법 또는 저장 표현(`+82…`·`tel:`) 하나. 틀리면 바깥 문법의 `InvalidPhone`."""
    try:
        return parse(value)
    except InvalidPhone as error:
        try:
            return PhoneNumber.from_canonical(value)
        except InvalidPhone:
            raise error from None


def mask(value: str) -> str:
    """마스킹 규칙(K30 이 쓴다) — 읽히는 번호는 `masked()`, 옛 값은 뒤 4자리만."""
    try:
        return read(value).masked()
    except InvalidPhone:
        return RawPhone(value).masked()


def validate(value: object) -> PhoneNumber:
    """폼·모델 검증 — 바깥 문법 또는 저장 표현. 틀리면 `ValidationError(code="invalid_phone")`."""
    if isinstance(value, PhoneNumber):
        return value
    try:
        return read(str(value))
    except InvalidPhone as error:
        raise ValidationError(str(error), code="invalid_phone") from error


class PhoneNumberFormField(forms.CharField):
    """폼 입력 — 읽히면 `formatted()` 로 돌려주고, 틀리면 `invalid_phone`."""

    def clean(self, value: object) -> object:
        text = super().clean(value)
        return validate(text).formatted() if text else text

    def prepare_value(self, value: object) -> object:
        return value.formatted() if isinstance(value, PhoneNumber) else value


class PhoneNumberField(models.CharField):  # type: ignore[type-arg]  # CharField 의 _ST·_GT 를 Stored 로
    """`canonical` 을 저장하고 읽으면 `PhoneNumber`(옛 값은 `RawPhone`). 기본 `pii="phone"`(M13)."""

    description = "전화번호(canonical)"

    def __init__(self, *args: object, pii: str = "phone", **kwargs: object) -> None:
        kwargs.setdefault("max_length", 40)
        self.pii = pii
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    def deconstruct(self) -> tuple[str, str, Sequence[object], dict[str, object]]:
        name, _, args, kwargs = super().deconstruct()
        if kwargs.get("max_length") == 40:
            del kwargs["max_length"]
        if self.pii != "phone":
            kwargs["pii"] = self.pii
        return name, "sandcorp_kit.core.phone.PhoneNumberField", args, kwargs

    def from_db_value(
        self, value: str | None, expression: object, connection: object
    ) -> Stored | str | None:
        return value if not value else _stored(value)

    def to_python(self, value: object) -> Stored | str | None:
        if value is None or value == "" or isinstance(value, PhoneNumber | RawPhone):
            return value  # 빈 값은 CharField 와 같이 그대로
        return validate(value)

    def get_prep_value(self, value: object) -> object:
        """저장·대조 값 — 읽히면 `canonical`, 옛 값(파싱 안 됨)은 원문 그대로(원문 대조)."""
        if isinstance(value, PhoneNumber):
            return value.canonical
        if isinstance(value, RawPhone):
            return value.raw
        if isinstance(value, str) and value:
            try:
                return validate(value).canonical
            except ValidationError:
                return value
        return super().get_prep_value(value)

    def run_validators(self, value: object) -> None:
        super().run_validators(self.get_prep_value(value))

    def value_to_string(self, obj: models.Model) -> str:
        value = self.value_from_object(obj)
        return "" if value is None else str(self.get_prep_value(value))

    def formfield(self, **kwargs: object) -> forms.Field | None:
        return super().formfield(**{"form_class": PhoneNumberFormField, **kwargs})  # type: ignore[arg-type]


def _stored(value: str) -> Stored:
    try:
        return PhoneNumber.from_canonical(value)
    except InvalidPhone:
        return RawPhone(value)
