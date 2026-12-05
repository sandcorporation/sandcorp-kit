"""필드 암호화의 키 묶음과 봉인(spec/modules/privacy.md 「암호화」).

- 값 모양: `enc1:<kid>:<base64url(nonce 12바이트 ‖ 암호문 ‖ 태그)>` — AES-256-GCM, 값 앞에 키 id.
  연관 데이터(AAD)는 `<앱 라벨>.<모델>.<필드>` 라서 암호문을 다른 열로 옮기면 열리지 않는다.
- 키 묶음은 환경 변수(또는 설정 `SANDCORP_KIT["CRYPTO"]`) — 운영 묶음 `KIT_ENCRYPTION_KEYS`
  (`kid:키,kid:키…`, **첫 키가 쓰기 키**), 블라인드 인덱스 키 `KIT_BLIND_INDEX_KEY`(`id:키`,
  암호화 키와 별개), 복구 묶음 `KIT_RECOVERY_KEYS`(운영 환경 변수 밖 — 복원 때만 일시 적재).
  키는 base64url 로 쓴 32바이트다. 고객 KMS 는 `set_key_provider` 확장 지점.
- 키·평문은 오류·repr·로그에 나가지 않는다 — 오류에는 키 id 만 싣는다.
- `cryptography` 는 extras `privacy` — 처음 쓰는 순간에 import 한다(없으면 501).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

from django.conf import settings

from sandcorp_kit.core import ids
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import FeatureUnavailable, KitConfigError

PREFIX = "enc1"
KID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
ENV_KEYS = "KIT_ENCRYPTION_KEYS"
ENV_RECOVERY = "KIT_RECOVERY_KEYS"
ENV_INDEX = "KIT_BLIND_INDEX_KEY"
DEV_KID = "dev"
_NONCE = 12


class DecryptionFailed(KitConfigError):
    """값을 풀지 못했다 — 키가 없거나(복구 키를 적재했나) 값이 바뀌었다. 키 id 만 싣는다."""


class KeySet(Protocol):
    """키 공급자가 돌려주는 묶음의 읽기 면(고객 KMS 가 이 모양을 맞춘다)."""

    @property
    def current(self) -> str: ...
    @property
    def operating(self) -> Mapping[str, bytes]: ...
    @property
    def recovery(self) -> Mapping[str, bytes]: ...
    @property
    def index_id(self) -> str: ...
    @property
    def index_key(self) -> bytes: ...

    def key_for(self, kid: str) -> bytes | None: ...


class KeyProvider(Protocol):
    def load(self) -> KeySet: ...


@dataclass(frozen=True, slots=True, repr=False)
class Keys:
    """키 묶음. `repr` 에 키 바이트가 나가지 않는다."""

    current: str
    operating: Mapping[str, bytes]
    recovery: Mapping[str, bytes] = field(default_factory=dict)
    index_id: str = ""
    index_key: bytes = b""

    def __repr__(self) -> str:
        return f"Keys(current={self.current!r}, operating={sorted(self.operating)})"

    def key_for(self, kid: str) -> bytes | None:
        return self.operating.get(kid) or self.recovery.get(kid)


_provider: KeyProvider | None = None


def set_key_provider(provider: KeyProvider | None) -> None:
    """고객 KMS 확장 지점. `None` 이면 환경 변수·설정."""
    global _provider
    _provider = provider


@lru_cache(maxsize=64)
def _decode_bundle(raw: str) -> tuple[tuple[str, bytes], ...]:
    found: list[tuple[str, bytes]] = []
    for part in (p.strip() for p in raw.split(",")):
        if not part:
            continue
        kid, _, material = part.partition(":")
        if not KID_PATTERN.fullmatch(kid):
            raise KitConfigError(f"암호화 키 id 는 소문자·숫자·-·_ 32자 이내: {kid!r}")
        try:
            key = base64.urlsafe_b64decode(material + "=" * (-len(material) % 4))
        except ValueError as error:
            raise KitConfigError(f"암호화 키 {kid} 가 base64url 이 아니다") from error
        if len(key) != 32:
            raise KitConfigError(f"암호화 키 {kid} 는 32바이트여야 한다")
        found.append((kid, key))
    if len({kid for kid, _ in found}) != len(found):
        raise KitConfigError("암호화 키 id 가 겹친다")
    return tuple(found)


def _bundle(name: str, env: str) -> dict[str, bytes]:
    conf = kit_settings().get("CRYPTO", {})
    raw = conf.get(name) if isinstance(conf, Mapping) else None
    text = str(raw) if raw else os.environ.get(env, "")
    return dict(_decode_bundle(text))


def new_key() -> str:
    """새 키 재료(base64url 32바이트) — 운영 명령이 새 키를 만들 때."""
    return base64.urlsafe_b64encode(ids.token_bytes(32)).decode().rstrip("=")


def _dev_allowed() -> bool:
    from sandcorp_kit.core.ext.boundary import current_policy

    return current_policy().fake_allowed


def _dev_key() -> bytes:
    return hashlib.sha256(b"sandcorp-kit:crypto:dev:" + str(settings.SECRET_KEY).encode()).digest()


def keys() -> KeySet:
    """지금의 키 묶음. 키가 없으면 설정 오류 — `DEMO_MODE`·`ALLOW_FAKE`·`TESTING` 에서만 개발 키."""
    if _provider is not None:
        return _provider.load()
    operating = _bundle("KEYS", ENV_KEYS)
    index = _bundle("INDEX_KEY", ENV_INDEX)
    dev = False
    if not operating:
        if not _dev_allowed():
            raise KitConfigError(
                f"암호화 키가 없다 — 환경 변수 {ENV_KEYS}(`kid:키`) 나 SANDCORP_KIT CRYPTO.KEYS"
            )
        operating, dev = {DEV_KID: _dev_key()}, True
    if len(index) > 1:
        raise KitConfigError("블라인드 인덱스 키는 하나다(`id:키`)")
    if index:
        index_id, index_key = next(iter(index.items()))
    elif dev:
        index_id, index_key = DEV_KID, hashlib.sha256(b"index:" + _dev_key()).digest()
    else:
        raise KitConfigError(f"블라인드 인덱스 키가 없다 — 환경 변수 {ENV_INDEX}(`id:키`)")
    recovery = _bundle("RECOVERY_KEYS", ENV_RECOVERY)
    overlap = sorted(set(operating) & set(recovery))
    if overlap:
        raise KitConfigError(f"운영 묶음과 복구 묶음에 같은 키 id: {', '.join(overlap)}")
    return Keys(next(iter(operating)), operating, recovery, index_id, index_key)


def available() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def _aead(key: bytes) -> object:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as error:
        raise FeatureUnavailable(
            "privacy", "필드 암호화에는 cryptography 가 필요하다 — sandcorp-kit[privacy]"
        ) from error
    return AESGCM(key)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


_SEALED = re.compile(rf"{PREFIX}:{KID_PATTERN.pattern}:[A-Za-z0-9_-]+={{0,2}}")


def is_envelope(value: object) -> bool:
    """DB·직렬화 파일에서 읽은 값이 봉투(`enc1:` 로 시작)인가 — 형식이 손상돼도 봉투로 본다
    (복호 실패). 앱이 새로 넣는 값에는 쓰지 않는다(`get_prep_value` 는 문자열이면 늘 평문 봉인)."""
    return isinstance(value, str) and value.startswith(PREFIX + ":")


def is_sealed(value: object) -> bool:
    """봉인된 값 *모양* — 접두어·키 id 형식·base64url 몸통을 모두 갖춘 것(키 id 를 믿을 수 있다)."""
    return isinstance(value, str) and _SEALED.fullmatch(value) is not None


def key_id_of(token: str) -> str | None:
    """봉인된 값의 키 id. 봉인된 값이 아니면 None."""
    if not is_sealed(token):
        return None
    parts = token.split(":", 2)
    return parts[1] if len(parts) == 3 else None


def seal(plain: str, aad: str, *, nonce: bytes | None = None) -> str:
    """쓰기 키로 봉인한다. `nonce` 는 벡터 시험 전용 — 운영에서는 항상 무작위."""
    ring = keys()
    kid = ring.current
    key = ring.operating[kid]
    iv = nonce if nonce is not None else ids.token_bytes(_NONCE)
    sealed = _aead(key).encrypt(iv, plain.encode(), aad.encode())  # type: ignore[attr-defined]
    return f"{PREFIX}:{kid}:{_b64(iv + sealed)}"


def unseal(token: str, aad: str) -> str:
    """봉인을 푼다. 운영·복구 묶음 어디에도 키가 없거나 값이 바뀌었으면 `DecryptionFailed`."""
    kid = key_id_of(token)
    if kid is None:  # 접두어만 있고 형식이 손상된 봉투도 여기다 — 입력 조각을 싣지 않는다
        raise DecryptionFailed("봉인된 값이 아니거나 형식이 손상됐다")
    key = keys().key_for(kid)
    if key is None:
        raise DecryptionFailed(f"키 {kid} 를 모른다 — 복구 키를 적재했나")
    body = token.split(":", 2)[2]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        plain = _aead(key).decrypt(raw[:_NONCE], raw[_NONCE:], aad.encode())  # type: ignore[attr-defined]
    except FeatureUnavailable:
        raise
    except Exception:  # InvalidTag·ValueError — 원인 메시지에 값이 실리지 않게 감춘다
        raise DecryptionFailed(
            f"키 {kid} 로 풀 수 없다 — 값이 바뀌었거나 다른 열의 것이다"
        ) from None
    return bytes(plain).decode()


def blind_digest(aad: str, normalized: str) -> str:
    """블라인드 인덱스 값 `<인덱스 키 id>:<hex>` — 열마다 따로 묶이게 AAD 를 섞는다."""
    ring = keys()
    mac = hmac.new(ring.index_key, f"{aad}\0{normalized}".encode(), hashlib.sha256)
    return f"{ring.index_id}:{mac.hexdigest()}"
