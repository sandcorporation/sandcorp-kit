"""머리 바이트로 아는 형식 — `complete` 가 선언한 형식과 대조한다(모르면 None: 대조 안 함)."""

from __future__ import annotations

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"%PDF-", "application/pdf"),
)


KNOWN = frozenset(content_type for _, content_type in _MAGIC)


def sniff(head: bytes) -> str | None:
    for magic, content_type in _MAGIC:
        if head.startswith(magic):
            return content_type
    return None


def matches(head: bytes, declared: str) -> bool:
    """머리 바이트가 선언과 어긋나지 않나 — 아는 형식이면 같아야 하고, 선언이 아는 형식이면
    머리도 그 형식이어야 한다(텍스트를 `image/png` 로 선언해도 거부)."""
    found = sniff(head)
    if found is None:
        return declared not in KNOWN
    return found == declared
