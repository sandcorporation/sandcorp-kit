"""TOTP(RFC 6238 — SHA-1, 6자리, 30초). 앞뒤 한 칸까지 받고, 한 번 쓴 칸은 다시 받지 않는다."""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
from datetime import datetime
from urllib.parse import quote, urlencode

from sandcorp_kit.core import ids

STEP = 30
DIGITS = 6


def new_totp_secret() -> str:
    return base64.b32encode(ids.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)


def step_of(at: datetime) -> int:
    return int(at.timestamp()) // STEP


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def match_step(secret: str, code: str, at: datetime, last_step: int) -> int | None:
    """맞는 칸 번호. 틀렸거나 이미 쓴 칸(`<= last_step`)이면 None."""
    if len(code) != DIGITS or not code.isdigit():
        return None
    now = step_of(at)
    for step in (now - 1, now, now + 1):
        if step > last_step and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    query = urlencode({"secret": secret, "issuer": issuer, "digits": DIGITS, "period": STEP})
    return f"otpauth://totp/{quote(issuer)}:{quote(account)}?{query}"
