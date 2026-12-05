"""마스킹 규칙(spec/modules/privacy.md 「마스킹」) — 종류별 규칙과 AI 입력 걸러내기.

규칙은 값 하나(글자)를 받아 마스킹한 글자를 낸다. 비어 있는 값(`None`·`""`)은 그대로 둔다.
고정 벡터: `spec/vectors/privacy/masking.json`. 확장 지점 `set_rule(kind, rule)` 로 종류별 규칙을
바꿀 수 있다(앱 `ready()` 에서, 한 번).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import cast

from sandcorp_kit.core import phone
from sandcorp_kit.core.encfields import UNREADABLE_MARKER, Unreadable
from sandcorp_kit.core.fields import PII_KINDS

Rule = Callable[[str], str]

_ADDRESS_UNIT = re.compile(r"(동|읍|면|리|로|길|가)$")


def mask_name(value: str) -> str:
    """`홍길동` → `홍*동`, `홍길` → `홍*`, 한 글자는 `*`."""
    size = len(value)
    if size <= 1:
        return "*" * size
    if size == 2:
        return f"{value[0]}*"
    return f"{value[0]}{'*' * (size - 2)}{value[-1]}"


def mask_phone(value: str) -> str:
    """`010-1234-5678` → `010-****-5678`(M0.2 ⑥ `PhoneNumber.masked`, 옛 값은 뒤 4자리만)."""
    return phone.mask(value)


def mask_email(value: str) -> str:
    """`hong@example.com` → `ho***@example.com`. 앞 부분이 짧으면 덜 보인다."""
    local, at, domain = value.rpartition("@")
    if not at or not local or not domain:
        return "***"
    keep = 2 if len(local) >= 4 else 1 if len(local) >= 2 else 0
    return f"{local[:keep]}***@{domain}"


def mask_address(value: str) -> str:
    """동(읍·면·리·도로명)까지 남기고 나머지는 `***`. 단위가 없으면 앞 두 마디만."""
    tokens = value.split()
    for index, token in enumerate(tokens):
        if index >= 1 and _ADDRESS_UNIT.search(token):
            rest = tokens[index + 1 :]
            return " ".join([*tokens[: index + 1], "***"]) if rest else " ".join(tokens)
    return " ".join([*tokens[:2], "***"]) if len(tokens) > 2 else "***"


def _star_digits_after(value: str, keep: int) -> str:
    """앞 `keep` 개 숫자만 남기고 나머지 숫자를 `*` 로(구분 글자는 그대로)."""
    seen = 0
    out: list[str] = []
    for char in value:
        if char.isdigit():
            seen += 1
            out.append(char if seen <= keep else "*")
        else:
            out.append(char)
    return "".join(out)


def mask_birth(value: str) -> str:
    """`1990-05-17` → `1990-**-**`(연도만). 연도가 없는 짧은 꼴은 앞 두 자리만."""
    digits = sum(c.isdigit() for c in value)
    return _star_digits_after(value, 4 if digits >= 8 else 2)


def mask_account(value: str) -> str:
    """계좌 뒤 4자리만(`110-123-456789` → `***-***-**6789`). 네 자리 이하는 모두 가린다."""
    digits = sum(c.isdigit() for c in value)
    if digits <= 4:
        return re.sub(r"\d", "*", value)
    seen = 0
    out: list[str] = []
    for char in value:
        if char.isdigit():
            seen += 1
            out.append(char if seen > digits - 4 else "*")
        else:
            out.append(char)
    return "".join(out)


def mask_rrn(value: str) -> str:
    """주민등록번호 — 생년월일 6자리만(`900101-1234567` → `900101-*******`)."""
    return _star_digits_after(value, 6)


def mask_text(value: str) -> str:
    """자유 서술(문의 본문 등) — 통째로 `***` (길이도 드러내지 않는다)."""
    return "***"


RULES: dict[str, Rule] = {
    "name": mask_name,
    "phone": mask_phone,
    "email": mask_email,
    "address": mask_address,
    "birth": mask_birth,
    "account": mask_account,
    "rrn": mask_rrn,
    "text": mask_text,
}
assert set(RULES) == set(PII_KINDS)


def set_rule(kind: str, rule: Rule) -> None:
    """종류의 마스킹 규칙을 바꾼다(확장 지점)."""
    if kind not in RULES:
        raise ValueError(f"모르는 pii 종류 {kind!r}")
    RULES[kind] = rule


def mask(kind: str, value: object) -> object:
    """`value` 를 `kind` 규칙으로. 비어 있으면 그대로, 글자가 아니면 글자로 바꿔 마스킹.
    풀 수 없는 봉인 값(`Unreadable`)은 마스킹하지 않고 표지 `[unreadable]` 로 낸다."""
    if isinstance(value, Unreadable):
        return UNREADABLE_MARKER
    if value is None or value == "":
        return value
    return RULES[kind](str(value))


def looks_masked(value: object) -> bool:
    """마스킹한 값을 되올린 것으로 보이나(`*` 가 들었다) — 가져오기가 거른다."""
    return isinstance(value, str) and ("*" in value or value == UNREADABLE_MARKER)


# AI 입력 걸러내기 ---------------------------------------------------------------------------

_RRN = re.compile(r"(?<!\d)\d{6}-?[1-8]\d{6}(?!\d)")
_PHONE = re.compile(r"(?<![\d+])(?:\+82[ -]?|0)\d{1,2}[- .]?\d{3,4}[- .]?\d{4}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub_text(text: str) -> str:
    """글 속의 주민번호·전화번호·메일 주소를 마스킹한다(AI 입력)."""
    text = _RRN.sub(lambda m: mask_rrn(m.group()), text)
    text = _EMAIL.sub(lambda m: mask_email(m.group()), text)
    return _PHONE.sub(lambda m: mask_phone(m.group()), text)


def scrub(value: object, kinds: Mapping[str, str] | None = None) -> object:
    """AI 입력 변수의 사본 — 표시된 필드 이름의 키는 종류 규칙으로, 나머지 글은 `scrub_text`."""
    kinds = kinds or {}
    if isinstance(value, Mapping):
        return {
            k: _by_key(kinds[k], v) if isinstance(k, str) and k in kinds else scrub(v, kinds)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(scrub(v, kinds) for v in value)  # check_adapters: allow — 목록·튜플
    return scrub_text(value) if isinstance(value, str) else value


def _by_key(kind: str, value: object) -> object:
    if isinstance(value, str):
        return mask(kind, value)
    if value is None:
        return None
    return cast(object, "***")
