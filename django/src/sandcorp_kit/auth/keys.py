"""인가 서버 서명 키(spec/modules/auth.md 「서명 키」).

- 알고리즘마다 활성 키 1개: 액세스 토큰 `EdDSA`(Ed25519), ID 토큰 `RS256`.
- `rotate(alg)`: 새 키를 활성으로, 옛 활성 키는 `retired` — JWKS 에 남아 옛 토큰 만료까지 검증된다.
- `revoke(kid)`: JWKS 에서 즉시 빠지고 그 kid 로 서명한 토큰은 다음 요청부터 거부된다. 키트 안의
  자원 서버는 키를 JWKS 캐시가 아니라 이 표에서 바로 읽는다(유예 0).
- 개인키는 `KEY_ENCRYPTION_KEY` 로 암호화해 저장하고, 내보내는 API 는 없다.
"""

from __future__ import annotations

from typing import Literal, cast

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from django.db import transaction

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.auth.crypto import decrypt, encrypt
from sandcorp_kit.auth.models import SigningKey
from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now

type Alg = Literal["EdDSA", "RS256"]
ALGS: tuple[Alg, ...] = ("EdDSA", "RS256")
type PrivateKey = ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey


def _generate(alg: Alg) -> PrivateKey:
    if alg == "EdDSA":
        return ed25519.Ed25519PrivateKey.generate()
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _public_jwk(key: PrivateKey, kid: str, alg: Alg) -> dict[str, str]:
    algorithm = jwt.get_algorithm_by_name(alg)
    jwk = cast(dict[str, str], algorithm.to_jwk(key.public_key(), as_dict=True))
    return {**jwk, "kid": kid, "alg": alg, "use": "sig"}


def _load(pem: bytes, alg: Alg) -> PrivateKey:
    key = serialization.load_pem_private_key(pem, password=None)
    wanted = ed25519.Ed25519PrivateKey if alg == "EdDSA" else rsa.RSAPrivateKey
    if not isinstance(key, wanted):
        raise ValueError(f"{alg} 키가 아니다")
    return key


def install(alg: Alg, pem: bytes, kid: str | None = None) -> SigningKey:
    """PEM 개인키를 새 활성 키로 넣는다(옛 활성 키는 `retired`). 시험은 고정 키를 넣는다."""
    key = _load(pem, alg)
    kid = kid or ids.token_urlsafe(12)
    with transaction.atomic():
        SigningKey.objects.filter(alg=alg, status=SigningKey.Status.ACTIVE).update(
            status=SigningKey.Status.RETIRED
        )
        return SigningKey.objects.create(
            kid=kid,
            alg=alg,
            private_key_encrypted=encrypt(pem),
            public_jwk=_public_jwk(key, kid, alg),
            created_at=now(),
        )


def rotate(alg: Alg) -> SigningKey:
    pem = _generate(alg).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return install(alg, pem)


def active_key(alg: Alg) -> SigningKey:
    """활성 키. 없으면 만든다(처음 발급할 때)."""
    row = SigningKey.objects.filter(alg=alg, status=SigningKey.Status.ACTIVE).first()
    return row if row is not None else rotate(alg)


def private_key(row: SigningKey) -> PrivateKey:
    return _load(decrypt(row.private_key_encrypted), cast(Alg, row.alg))


def private_pem(row: SigningKey) -> bytes:
    """서명 라이브러리(authlib)에 넘길 때만 쓴다. 응답·로그로 내보내지 않는다."""
    return decrypt(row.private_key_encrypted)


def revoke(kid: str) -> SigningKey:
    """유출 키 회수. 없는 kid 는 `SigningKey.DoesNotExist`."""
    with transaction.atomic():
        row = SigningKey.objects.select_for_update().get(kid=kid)
        if row.status != SigningKey.Status.REVOKED:
            before = row.status
            row.status = SigningKey.Status.REVOKED
            row.revoked_at = now()
            row.save(update_fields=["status", "revoked_at"])
            record_change(
                "auth.key.revoked",
                target_type="kit_auth.signingkey",
                target_id=row.kid,
                changes={"status": [before, row.status]},
                meta={"alg": row.alg},
            )
        return row


def jwks() -> dict[str, list[dict[str, str]]]:
    rows = SigningKey.objects.exclude(status=SigningKey.Status.REVOKED).order_by("created_at")
    return {"keys": [cast(dict[str, str], row.public_jwk) for row in rows]}


def public_key(kid: str) -> jwt.PyJWK | None:
    """검증용 공개키. 회수한 키와 모르는 kid 는 None."""
    row = SigningKey.objects.filter(kid=kid).exclude(status=SigningKey.Status.REVOKED).first()
    if row is None:
        return None
    return jwt.PyJWK(dict(cast(dict[str, str], row.public_jwk)), algorithm=row.alg)
