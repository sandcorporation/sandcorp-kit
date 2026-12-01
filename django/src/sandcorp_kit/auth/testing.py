"""시험 도구 — authkit `testing` 이식 + 가짜 구글·카카오·네이버(spec/modules/auth.md 「시험 도구」).

`FakeProviders` 는 `Transport` 다: `use_transport(fakes)` 로 꽂으면 키트의 바깥 호출을 받아
녹화 고정본(`spec/vectors/auth/recorded/<제공자>/`, 공식 문서 예시)을 재생한다. 모르는 주소는
`OSError` — 시험은 실네트워크에 닿지 않는다.

가짜 authorize 서버는 사람이 동의한 것처럼 `authorize(url, sub=...)` 로 콜백 질의를 만든다. 토큰
엔드포인트는 코드 1회·클라이언트·redirect_uri·PKCE(S256)를 실제 제공자처럼 검사한다.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import secrets
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from sandcorp_kit.auth.cimd import Connect, RawReply, SafeFetcher
from sandcorp_kit.auth.outbound import Outbound, Reply, Transport
from sandcorp_kit.auth.social import PRESETS, Provider
from sandcorp_kit.core.clock import now

# 시험 전용 고정 RSA 키(2048). 운영에서 쓰지 않는다 — RSA 키 생성은 시험 CPU 한도를 먹는다.
TEST_RSA_KID = "kit-test-rsa-1"
TEST_RSA_PEM = """\
-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQDSu8ktxp0O+Agt
bN/IncbYIz6KDXA84IVaT8ps4MIknoGPvQljxyM55Gx3AfCOMkNhixqyvB+kUb5U
ewD6VNPVD+VCsTcMLrCThNhPw91940NWYI1jIf3AiM4VWtBk1INFzzZgeQVcHozD
Xs8V0SjSWRRyygw5xXZDswdW5N6XeQcLPfcNnZHd7JG+teJjBrx84JVFfTy0X/aO
l1xt5S2Pe7EbTqYmjsqa7mta3qA3t0RyCFtiaUPyKjL7h6hRxm9pYLOIa/StSPJa
If8NRWgmNWjkpJsOAcG8R48Ugjz6idW6w/uysppO81wTwj8G4Ren1B4s/f/7pPz6
BGicFT8ZAgMBAAECggEACCNucpEgEarsjeyNe+7z9fbufGBmfENjgwhf1fKcLNPe
RxHS4gKXzq2Ors3pX2R7i7HWlx6CzlLF2fdiI0jRYYIapYe4i4TmFtxjijkTPcBg
Il7aNwDiDuR5qQN31t0KMND+1Zz24wbfAtCPiNUqEW2VR5WcAUMp/RVV7Dosiob1
C4YClios8ywjdwmj8xs02daxrxkuDrDhfwEgOssBS/YythU1RCWrKpmzCM5u9Xpn
nkS+/EobET5fsrua6E68qeFJHaWtpTzt2/cjnZ+p1+QgIXyvK+spgUsffzfPdTHI
oYQwp71QTLPJ1rgu2z9xxQ0vxfdaeM/ha9Aj7ffp7QKBgQD6vHq1tQtk/7sAwIxT
Aeg7sRKFWponO15oOwlaxQq8VO2KldTxO9cSBGvoATo6FKfurC4oIZwMnYKuJKIl
Ez/UMgO2xwwCu4DK4/dCVFHyTKrWFQcwdoarMP8RDDHDv2kCF3VpWWRdawU5yDnh
Q+q2Plh0GoOQX0PyK1ICoQXguwKBgQDXKFJdjEfSTqim0o7O7K8/P8OXX2u3Uaqn
HmPn+gyz4x2B098e4bjnMF27oyC7G72ZePHXtmzJwSOhc/H9b+vBSSuHB0mP8VGz
3NSAkJDLxIGRvNIL9Z0hn8CS1YIRWo9lj5oCUwmoNFULsCuokN1lTntHCPUuwnmy
vYvjShIcOwKBgQDJ9snM1YDRIOBLcc1WC2I5up7Vha5HzZ10zaDyWWcVXj9ccuXs
Tiwl2iPk5CA3qm2+ZThkoPXmf3VEukNVI9U1Ifg14Mz+4nOSed+vsOW1CyZMfPGm
isJc4IGEBNOM/gAibCzp59RdHxg9e9eLaL6Ff2CWXMj+oI3FYjmT3ooygwKBgEAn
KK/2BPBDPexH+gbe8b4FMDexXvfRJPYhjJ59o0372S990hhuK2jbtgcds8O2mMjr
FAlCvptFuG8KmEv+FCiUvaLMXHXL+ZWMsdwHvvTTCeM/js28FXcSICRn/xlXjEw3
Di/FPKrnt7f9dncTgsATL5TVqe2gVRMji1NhIZdDAoGBAKd2c3cLWFQqF5DUBq8x
puauyRwIHusT2r61KuzIjbWveGl1qTUaE7QVuWpYdRJAEhekwyl/lGfUxbqe6qLm
AaoBouO3xK7kUv8vREACsakr0a7OLsxWVSXgCs3rx4v1h+6QpuJ8bLqtV94CbL5c
bdW9pO4QqIZBZAZg55FogjVi
-----END PRIVATE KEY-----
"""

_RECORDED_FILES = {
    "google": ("token.json", "id_token.json", "jwks.json"),
    "kakao": ("token.json", "user_me.json"),
    "naver": ("token.json", "nid_me.json"),
}


def fixed_rsa_key() -> RSAPrivateKey:
    key = serialization.load_pem_private_key(TEST_RSA_PEM.encode(), password=None)
    assert isinstance(key, RSAPrivateKey)
    return key


def rsa_public_jwk(key: RSAPrivateKey, kid: str) -> dict[str, str]:
    numbers = key.public_key().public_numbers()

    def b64(value: int) -> str:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return {
        "kty": "RSA",
        "alg": "RS256",
        "use": "sig",
        "kid": kid,
        "n": b64(numbers.n),
        "e": b64(numbers.e),
    }


@dataclass
class _Grant:
    provider: str
    client_id: str
    redirect_uri: str
    challenge: str
    nonce: str
    sub: str
    email: str
    name: str


def _reply(status: int, body: object) -> Reply:
    return Reply(status, json.dumps(body, ensure_ascii=False).encode())


class FakeProviders:
    """가짜 제공자 셋. `clients` 는 제공자 이름 → (client_id, client_secret).

    한 번만 쓰는 조작(`tamper`) — 다음 응답 하나를 바꾼다:
    `token_status`, `token_body`(키 → 값, `None` 은 지움), `id_token`(클레임, `None` 은 지움),
    `id_token_alg`(`HS256` 이면 HMAC 으로 서명), `id_token_exp_offset`(초), `userinfo_status`,
    `userinfo_body`(통째로), `network_down`(참이면 `OSError`).
    """

    def __init__(self, recorded: Path, clients: Mapping[str, tuple[str, str]]) -> None:
        self.clients = dict(clients)
        self.recorded: dict[str, dict[str, Mapping[str, object]]] = {
            name: {
                file: cast(Mapping[str, object], json.loads((recorded / name / file).read_text()))
                for file in files
            }
            for name, files in _RECORDED_FILES.items()
        }
        self.key = fixed_rsa_key()
        self.codes: dict[str, _Grant] = {}
        self.tokens: dict[str, _Grant] = {}
        self.tamper: dict[str, object] = {}
        self.calls: list[Outbound] = []

    # ── 사람 쪽(브라우저) ──

    def authorize(
        self, url: str, *, sub: str, email: str = "", name: str = "", deny: bool = False
    ) -> dict[str, str]:
        """authorize 주소를 받아 콜백 질의(`code`·`state` 또는 `error`)를 돌려준다."""
        provider = self._provider_of(url, "authorize_url")
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        state = query.get("state", "")
        client_id = query.get("client_id", "")
        if client_id != self.clients[provider.name][0] or query.get("response_type") != "code":
            return {"error": "invalid_request", "state": state}
        challenge = query.get("code_challenge", "")
        if provider.caps.pkce and (not challenge or query.get("code_challenge_method") != "S256"):
            return {"error": "invalid_request", "state": state}
        if deny:
            return {"error": "access_denied", "state": state}
        code = secrets.token_urlsafe(16)
        self.codes[code] = _Grant(
            provider.name,
            client_id,
            query.get("redirect_uri", ""),
            challenge,
            query.get("nonce", ""),
            sub,
            email,
            name,
        )
        return {"code": code, "state": state}

    # ── 서버 쪽(Transport) ──

    def __call__(self, call: Outbound) -> Reply:
        self.calls.append(call)
        if self.tamper.pop("network_down", False):
            raise OSError("가짜 네트워크 끊김")
        for provider in PRESETS.values():
            if call.url == provider.token_url and call.method == "POST":
                return self._token(provider, dict(call.form or {}))
            if provider.userinfo_url and call.url == provider.userinfo_url:
                return self._userinfo(provider, call.headers.get("Authorization", ""))
            if provider.jwks_uri and call.url == provider.jwks_uri:
                return _reply(200, self.jwks())
        raise OSError(f"시험에 실네트워크 없음: {call.url}")

    def jwks(self) -> dict[str, object]:
        return {"keys": [rsa_public_jwk(self.key, TEST_RSA_KID)]}

    def _provider_of(self, url: str, attr: str) -> Provider:
        for provider in PRESETS.values():
            if url.startswith(getattr(provider, attr) + "?"):
                return provider
        raise OSError(f"모르는 주소: {url}")

    def _token(self, provider: Provider, form: dict[str, str]) -> Reply:
        status = self.tamper.pop("token_status", None)
        if isinstance(status, int):
            return _reply(status, {"error": "server_error"})
        grant = self.codes.pop(form.get("code", ""), None)
        client_id, client_secret = self.clients[provider.name]
        if form.get("client_id") != client_id or form.get("client_secret") != client_secret:
            return _reply(401, {"error": "invalid_client"})
        if grant is None or grant.provider != provider.name:
            return _reply(400, {"error": "invalid_grant"})
        if form.get("redirect_uri") != grant.redirect_uri or form.get("grant_type") != (
            "authorization_code"
        ):
            return _reply(400, {"error": "invalid_grant"})
        if grant.challenge:
            verifier = form.get("code_verifier", "")
            digest = hashlib.sha256(verifier.encode()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != grant.challenge:
                return _reply(400, {"error": "invalid_grant"})
        recorded = self.recorded[provider.name]["token.json"]
        body = copy.deepcopy(cast(dict[str, object], recorded["body"]))
        access = secrets.token_urlsafe(24)
        self.tokens[access] = grant
        body["access_token"] = access
        if "refresh_token" in body:
            body["refresh_token"] = secrets.token_urlsafe(24)
        if provider.caps.oidc:
            body["id_token"] = self._id_token(grant)
        overrides = self.tamper.pop("token_body", {})
        for key, value in cast(Mapping[str, object], overrides).items():
            if value is None:
                body.pop(key, None)
            else:
                body[key] = value
        return _reply(200, body)

    def _id_token(self, grant: _Grant) -> str:
        recorded = self.recorded["google"]["id_token.json"]
        claims = copy.deepcopy(cast(dict[str, object], recorded["claims"]))
        at = int(now().timestamp())
        offset = self.tamper.pop("id_token_exp_offset", 3600)
        claims.update(
            aud=grant.client_id,
            azp=grant.client_id,
            sub=grant.sub,
            email=grant.email,
            name=grant.name,
            nonce=grant.nonce,
            iat=at,
            exp=at + cast(int, offset),
        )
        for key, value in cast(Mapping[str, object], self.tamper.pop("id_token", {})).items():
            if value is None:
                claims.pop(key, None)
            else:
                claims[key] = value
        if self.tamper.pop("id_token_alg", None) == "HS256":
            return jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": TEST_RSA_KID})
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": TEST_RSA_KID})

    def _userinfo(self, provider: Provider, authorization: str) -> Reply:
        status = self.tamper.pop("userinfo_status", None)
        if isinstance(status, int):
            return _reply(status, {"msg": "error"})
        grant = self.tokens.get(authorization.removeprefix("Bearer "))
        if grant is None or grant.provider != provider.name:
            return _reply(401, {"msg": "this access token does not exist", "code": -401})
        if "userinfo_body" in self.tamper:
            return _reply(200, self.tamper.pop("userinfo_body"))
        file = "user_me.json" if provider.name == "kakao" else "nid_me.json"
        body = copy.deepcopy(cast(dict[str, object], self.recorded[provider.name][file]["body"]))
        if provider.name == "kakao":
            body["id"] = int(grant.sub)
            account = cast(dict[str, object], body["kakao_account"])
            account["email"] = grant.email
            cast(dict[str, object], account["profile"])["nickname"] = grant.name
        else:
            response = cast(dict[str, object], body["response"])
            response.update(id=grant.sub, email=grant.email, nickname=grant.name)
        return _reply(200, body)


class FakeIssuer:
    """가짜 외부 IdP(자원 서버 시험) — Ed25519 키로 액세스 토큰을 서명하고 JWKS 를 내준다.

    `Transport` 이기도 하다: `jwks_uri` 만 받고 나머지 주소는 `fallback`(없으면 `OSError`).
    `rotate()` 는 새 키를 만들고 옛 키를 JWKS 에서 뺀다.
    """

    def __init__(
        self,
        iss: str,
        jwks_uri: str,
        *,
        audience: str,
        tenant_claim: str = "tenant",
        fallback: Transport | None = None,
    ) -> None:
        self.iss, self.jwks_uri, self.audience = iss, jwks_uri, audience
        self.tenant_claim = tenant_claim
        self.fallback = fallback
        self.serving = True
        self._serial = 0
        self.rotate()

    def rotate(self) -> str:
        self._serial += 1
        self.kid = f"fake-ed25519-{self._serial}"
        self.key = Ed25519PrivateKey.generate()
        return self.kid

    def jwks(self) -> dict[str, object]:
        jwk = cast(
            dict[str, object], json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(self.key.public_key()))
        )
        jwk.update(kid=self.kid, use="sig", alg="EdDSA")
        return {"keys": [jwk]}

    def token(
        self,
        sub: str,
        *,
        scope: str = "",
        client_id: str = "fake-client",
        tenant: str | None = None,
        typ: str | None = "at+jwt",
        lifetime: int = 600,
        **overrides: object,
    ) -> str:
        at = int(now().timestamp())
        claims: dict[str, object] = {
            "iss": self.iss,
            "sub": sub,
            "aud": self.audience,
            "client_id": client_id,
            "scope": scope,
            "jti": secrets.token_hex(8),
            "iat": at,
            "exp": at + lifetime,
        }
        if tenant is not None:
            claims[self.tenant_claim] = tenant
        for key, value in overrides.items():
            if value is None:
                claims.pop(key, None)
            else:
                claims[key] = value
        headers: dict[str, str] = {"kid": self.kid} | ({"typ": typ} if typ else {})
        return jwt.encode(claims, self.key, algorithm="EdDSA", headers=headers)

    def __call__(self, call: Outbound) -> Reply:
        if call.url == self.jwks_uri:
            if not self.serving:
                raise OSError("가짜 IdP 내려감")
            return _reply(200, self.jwks())
        if self.fallback is not None:
            return self.fallback(call)
        raise OSError(f"시험에 실네트워크 없음: {call.url}")


# ── 인가 서버 시험 도구(spec/modules/auth.md 「시험 도구(인가 서버)」) ─────────────

TEST_ED25519_KID = "kit-test-ed25519-1"
# 고정 시드(0..31)의 Ed25519 키. 운영에서 쓰지 않는다.
_TEST_ED25519_SEED = bytes(range(32))


def fixed_ed25519_pem(seed: bytes = _TEST_ED25519_SEED) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(seed).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def install_test_keys() -> None:
    """인가 서버에 시험 고정 키(EdDSA·RS256)를 활성 키로 넣는다 — 키 생성 CPU 를 쓰지 않는다."""
    from sandcorp_kit.auth import keys

    keys.install("EdDSA", fixed_ed25519_pem(), TEST_ED25519_KID)
    keys.install("RS256", TEST_RSA_PEM.encode(), TEST_RSA_KID)


def pkce_pair(verifier: str | None = None) -> tuple[str, str]:
    """(code_verifier, S256 code_challenge)."""
    verifier = verifier or secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def recorded_cimd(recorded: Path, *, address: str = "160.79.104.10") -> SafeFetcher:
    """녹화한 CIMD 문서(`spec/vectors/auth/cimd/*.json`)를 내주는 `SafeFetcher`.

    해석기는 문서 주소의 호스트를 공개 주소 `address` 로, 연결기는 녹화본을 재생한다 — SSRF 검사는
    실제 fetcher 그대로 거친다. 모르는 주소는 `OSError`.
    """
    recorded_doc = json.loads(recorded.read_text())
    source = str(recorded_doc["source"])
    parts = urllib.parse.urlsplit(source)

    def resolve(host: str, port: int) -> list[str]:
        if host != parts.hostname:
            raise OSError(f"모르는 호스트 {host}")
        return [address]

    def connect(call: Connect) -> RawReply:
        if (call.ip, call.host, call.target) != (address, parts.hostname, parts.path):
            raise OSError("모르는 주소")
        headers = {k.lower(): str(v) for k, v in recorded_doc["headers"].items()}
        return RawReply(
            int(recorded_doc["status"]), headers, json.dumps(recorded_doc["body"]).encode()
        )

    return SafeFetcher(resolver=resolve, connector=connect)
