"""식별자·난수 주입(spec/modules/core.md 「식별자·난수」).

키트 코드는 `secrets`·`uuid4`·`random` 대신 이 모듈의 함수를 쓴다(`ruff` TID251 이 막는다).
설정 `SANDCORP_KIT["IDS"]` 는 인자 없이 만들 수 있는 `Ids` 의 경로(기본 `SystemIds`).
시험은 `use_ids(SeededIds(...))` 로 바꾼다.

ULID(26자, Crockford base32): 앞 48비트는 키트 시계(`core.clock.now`)의 밀리초,
뒤 80비트는 `Ids` 의 난수.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol, cast

from django.utils.module_loading import import_string

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


class Ids(Protocol):
    def token_bytes(self, nbytes: int) -> bytes: ...


class SystemIds:
    """운영 기본 — 암호학적 난수(`secrets`)."""

    def token_bytes(self, nbytes: int) -> bytes:
        return secrets.token_bytes(nbytes)


class SeededIds:
    """시험용 — 씨앗과 호출 차례로 정해지는 바이트. 운영에 쓰지 않는다."""

    def __init__(self, seed: str = "kit") -> None:
        self.seed = seed
        self.count = 0

    def token_bytes(self, nbytes: int) -> bytes:
        out = b""
        while len(out) < nbytes:
            self.count += 1
            out += hashlib.sha256(f"{self.seed}:{self.count}".encode()).digest()
        return out[:nbytes]


_overrides: list[Ids] = []


def ids() -> Ids:
    if _overrides:
        return _overrides[-1]
    path = kit_settings().get("IDS", "sandcorp_kit.core.ids.SystemIds")
    return cast(Ids, import_string(str(path))())


@contextmanager
def use_ids(value: Ids) -> Iterator[Ids]:
    _overrides.append(value)
    try:
        yield value
    finally:
        _overrides.remove(value)


def token_bytes(nbytes: int) -> bytes:
    return ids().token_bytes(nbytes)


def token_hex(nbytes: int) -> str:
    return token_bytes(nbytes).hex()


def token_urlsafe(nbytes: int) -> str:
    return base64.urlsafe_b64encode(token_bytes(nbytes)).rstrip(b"=").decode("ascii")


def new_ulid() -> str:
    millis = int(now().timestamp() * 1000)
    value = (millis & ((1 << 48) - 1)) << 80 | int.from_bytes(token_bytes(10))
    chars = []
    for _ in range(26):
        chars.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))
