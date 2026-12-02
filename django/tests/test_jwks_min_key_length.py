"""외부 JWK 집합의 RS256 공개키는 2048비트 이상만 받는다(RFC 7518 §3.3).

Spring 판 `JwksKeyLengthTest` 와 같은 계약.
"""

import base64

from cryptography.hazmat.primitives.asymmetric import rsa

from sandcorp_kit.auth.jwks import usable_keys


def _b64(number: int) -> str:
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _jwk(bits: int, kid: str) -> dict[str, object]:
    numbers = (
        rsa.generate_private_key(public_exponent=65537, key_size=bits).public_key().public_numbers()
    )
    return {"kty": "RSA", "kid": kid, "n": _b64(numbers.n), "e": _b64(numbers.e)}


def test_rsa_keys_below_2048_bits_are_refused() -> None:
    keys = usable_keys({"keys": [_jwk(1024, "short"), _jwk(2048, "ok")]})
    assert set(keys) == {"ok"}
