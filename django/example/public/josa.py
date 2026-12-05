"""조사 고르기 — 받침에 맞춰 「로/으로」."""


def euro(word: str) -> str:
    """받침 없음·ㄹ 받침이면 「로」, 그 밖의 받침이면 「으로」. 한글이 아니면 「로」."""
    last = ord(word[-1]) if word else 0
    if 0xAC00 <= last <= 0xD7A3:
        batchim = (last - 0xAC00) % 28
        return word + ("로" if batchim in (0, 8) else "으로")
    return word + "로"
