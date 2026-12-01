"""SMS·LMS 길이 — 솔라피 기준 EUC-KR 바이트(spec/modules/notify.md 「길이」).

한글·기호 2바이트, 영문·숫자·공백·줄바꿈 1바이트. 90바이트까지 SMS, 넘으면 LMS, LMS 2,000바이트
초과는 거부. EUC-KR(KS X 1001)로 표현할 수 없는 문자(이모지·확장 한글 등)는 몰래 바꾸지 않고
거부한다 — Python `euc_kr` 의 8바이트 조합 시퀀스(확장 한글)도 표현 불가로 본다.
"""

from __future__ import annotations

from typing import Literal

from sandcorp_kit.core.errors import InvalidArgs

SMS_MAX = 90
LMS_MAX = 2000


class Unencodable(InvalidArgs):
    code = "unencodable_char"


class TooLong(InvalidArgs):
    code = "message_too_long"


def char_bytes(char: str) -> int | None:
    try:
        size = len(char.encode("euc_kr"))
    except UnicodeEncodeError:
        return None
    return size if size <= 2 else None


def euckr_length(text: str) -> int:
    """바이트 수. 표현할 수 없는 문자가 있으면 `Unencodable`(`position` 은 0부터 센 문자 위치)."""
    total = 0
    for position, char in enumerate(text):
        size = char_bytes(char)
        if size is None:
            raise Unencodable(
                f"EUC-KR 로 보낼 수 없는 문자: U+{ord(char):04X}",
                fields={"body": ["unencodable_char"]},
                extra={"position": str(position), "char": f"U+{ord(char):04X}"},
            )
        total += size
    return total


def text_kind(text: str) -> Literal["sms", "lms"]:
    """SMS 인지 LMS 인지 키트가 정한다(대행사 자동 판별에 맡기지 않는다)."""
    size = euckr_length(text)
    if size > LMS_MAX:
        raise TooLong(
            f"LMS 는 {LMS_MAX}바이트까지: {size}",
            fields={"body": ["message_too_long"]},
            extra={"bytes": str(size)},
        )
    return "sms" if size <= SMS_MAX else "lms"
