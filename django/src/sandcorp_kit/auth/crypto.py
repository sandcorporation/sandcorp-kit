"""비밀 저장(spec/modules/auth.md 「비밀 저장」).

- 일회 값(재설정 링크·인가 코드·리프레시 토큰·확인 코드): `hash_secret`
  — HMAC-SHA256(서버 비밀) 만 저장.
- 되읽어야 하는 비밀(TOTP 공유 비밀·서명 개인키): `encrypt`/`decrypt`
  — `KEY_ENCRYPTION_KEY` 로 Fernet.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.auth.conf import auth_settings
from sandcorp_kit.core import ids


def new_secret(nbytes: int = 32) -> str:
    return ids.token_urlsafe(nbytes)


def hash_secret(value: str) -> str:
    key = hashlib.sha256(b"sandcorp-kit:auth:" + settings.SECRET_KEY.encode()).digest()
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


def derive_secret(label: str, value: str) -> str:
    """`value` 에서 서버 비밀로 정해지는 비밀 값(HMAC-SHA256, 43자) — 같은 입력은 늘 같은 값."""
    key = hashlib.sha256(b"sandcorp-kit:auth:derive:" + settings.SECRET_KEY.encode()).digest()
    digest = hmac.new(key, f"{label}:{value}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _fernet() -> Fernet:
    raw = auth_settings().key_encryption_key
    if not raw:
        raise ImproperlyConfigured("SANDCORP_KIT['AUTH']['KEY_ENCRYPTION_KEY'] 가 없다")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


def encrypt(value: bytes) -> str:
    return _fernet().encrypt(value).decode()


def decrypt(value: str) -> bytes:
    try:
        return _fernet().decrypt(value.encode())
    except InvalidToken as error:
        raise ImproperlyConfigured("KEY_ENCRYPTION_KEY 로 풀 수 없다 — 키가 바뀌었나") from error
