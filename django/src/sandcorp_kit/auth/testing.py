"""시험 도구 — authkit `testing` 이식 + 가짜 구글·카카오·네이버(spec/modules/auth.md 「시험 도구」).

`FakeProviders` 는 관문 `FakeNetwork` 위의 가짜 서버다: `use_network(fakes.network)` 로 꽂으면
키트의 바깥 호출이 관문 검사를 그대로 거친 뒤 여기 닿고, 녹화 고정본
(`spec/vectors/auth/recorded/<제공자>/`, 공식 문서 예시)을 재생한다. 제공자 이름은 공인 주소
`FAKE_PUBLIC_IP` 로 풀린다. 모르는 이름은 해석 실패 — 시험은 실네트워크에 닿지 않는다.

가짜 authorize 서버는 사람이 동의한 것처럼 `authorize(url, sub=...)` 로 콜백 질의를 만든다. 토큰
엔드포인트는 코드 1회·클라이언트·redirect_uri·PKCE(S256)를 실제 제공자처럼 검사한다.
"""

from __future__ import annotations

import base64
import copy
import functools
import hashlib
import json
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from sandcorp_kit.auth.cimd import SafeFetcher
from sandcorp_kit.auth.social import OIDC_ID_TOKEN_ALGS, PRESETS, Provider
from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply, Handler
from sandcorp_kit.core.outbound.wire import Request

# 가짜 제공자·IdP 의 이름이 풀리는 공인 주소(문서용 example.com 대역).
FAKE_PUBLIC_IP = "93.184.215.14"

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


@functools.cache
def fixed_rsa_key() -> RSAPrivateKey:
    """시험 고정 RSA 키 — 읽는 데 11ms 라 한 번만 읽는다(키 객체는 바뀌지 않는다)."""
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


def _reply(status: int, body: object) -> FakeReply:
    encoded = json.dumps(body, ensure_ascii=False).encode()
    return FakeReply(status, {"Content-Type": "application/json"}, encoded)


def _kakao_me(body: dict[str, object], grant: _Grant) -> None:
    body["id"] = int(grant.sub)
    account = cast(dict[str, object], body["kakao_account"])
    account["email"] = grant.email
    cast(dict[str, object], account["profile"])["nickname"] = grant.name


def _naver_me(body: dict[str, object], grant: _Grant) -> None:
    response = cast(dict[str, object], body["response"])
    response.update(id=grant.sub, email=grant.email, nickname=grant.name)


# OIDC 가 아닌 제공자의 녹화 사용자 정보 파일과, 그 본문에 발급 사용자를 넣는 함수.
_USERINFO: dict[str, tuple[str, Callable[[dict[str, object], _Grant], None]]] = {
    "kakao": ("user_me.json", _kakao_me),
    "naver": ("nid_me.json", _naver_me),
}


def _serve(net: FakeNetwork, url: str, handler: Handler) -> None:
    net.add_host(urllib.parse.urlsplit(url).hostname or "", [FAKE_PUBLIC_IP])
    net.route(url, handler)


class FakeProviders:
    """가짜 제공자 셋. `clients` 는 제공자 이름 → (client_id, client_secret).

    한 번만 쓰는 조작(`tamper`) — 다음 응답 하나를 바꾼다:
    `token_status`, `token_body`(키 → 값, `None` 은 지움), `id_token`(클레임, `None` 은 지움),
    `id_token_alg`(`HS256` 이면 HMAC 으로 서명), `id_token_exp_offset`(초), `userinfo_status`,
    `userinfo_body`(통째로), `network_down`(참이면 연결 실패).

    `net` 을 주면 그 `FakeNetwork` 에 제공자 끝점을 더한다(시험이 먼저 정한 `dns` 는 덮지 않는다).
    """

    def __init__(
        self,
        recorded: Path,
        clients: Mapping[str, tuple[str, str]],
        *,
        net: FakeNetwork | None = None,
    ) -> None:
        self.net = net or FakeNetwork()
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
        for provider in PRESETS.values():
            _serve(self.net, provider.token_url, self._token_handler(provider))
            if provider.userinfo_url:
                _serve(self.net, provider.userinfo_url, self._userinfo_handler(provider))
            if provider.jwks_uri:
                _serve(self.net, provider.jwks_uri, self._jwks_handler)

    @property
    def network(self) -> Network:
        """`use_network(fakes.network)` 로 꽂는다."""
        return self.net.network

    @property
    def calls(self) -> list[Request]:
        """요청 바이트를 받은 요청들."""
        return self.net.calls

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
        code = ids.token_urlsafe(16)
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

    # ── 서버 쪽(FakeNetwork 경로) ──

    def _down(self) -> bool:
        return bool(self.tamper.pop("network_down", False))

    def _token_handler(self, provider: Provider) -> Handler:
        def handle(request: Request) -> FakeReply:
            if self._down():
                return FakeReply(fail="connect")
            if request.method != "POST":
                return _reply(405, {"error": "method_not_allowed"})
            form = dict(urllib.parse.parse_qsl(request.body.decode()))
            return self._token(provider, form)

        return handle

    def _userinfo_handler(self, provider: Provider) -> Handler:
        def handle(request: Request) -> FakeReply:
            if self._down():
                return FakeReply(fail="connect")
            headers = {name.lower(): value for name, value in request.headers}
            return self._userinfo(provider, headers.get("authorization", ""))

        return handle

    def _jwks_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        return _reply(200, self.jwks())

    def jwks(self) -> dict[str, object]:
        return {"keys": [rsa_public_jwk(self.key, TEST_RSA_KID)]}

    def _provider_of(self, url: str, attr: str) -> Provider:
        for provider in PRESETS.values():
            if url.startswith(getattr(provider, attr) + "?"):
                return provider
        raise OSError(f"모르는 주소: {url}")

    def _token(self, provider: Provider, form: dict[str, str]) -> FakeReply:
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
        access = ids.token_urlsafe(24)
        self.tokens[access] = grant
        body["access_token"] = access
        if "refresh_token" in body:
            body["refresh_token"] = ids.token_urlsafe(24)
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

    def _userinfo(self, provider: Provider, authorization: str) -> FakeReply:
        status = self.tamper.pop("userinfo_status", None)
        if isinstance(status, int):
            return _reply(status, {"msg": "error"})
        grant = self.tokens.get(authorization.removeprefix("Bearer "))
        if grant is None or grant.provider != provider.name:
            return _reply(401, {"msg": "this access token does not exist", "code": -401})
        if "userinfo_body" in self.tamper:
            return _reply(200, self.tamper.pop("userinfo_body"))
        file, fill = _USERINFO[provider.name]
        body = copy.deepcopy(cast(dict[str, object], self.recorded[provider.name][file]["body"]))
        fill(body, grant)
        return _reply(200, body)


class FakeIssuer:
    """가짜 외부 IdP(자원 서버 시험) — Ed25519 키로 액세스 토큰을 서명하고 JWKS 를 내준다.

    `FakeNetwork` 위에서 `jwks_uri` 를 내준다(`use_network(idp.network)`). `net` 을 주면 그
    네트워크에 더한다(다른 가짜와 함께 쓰거나 시험이 먼저 정한 `dns` 를 살린다). `jwks_uri` 의
    이름은 `FAKE_PUBLIC_IP` 로 풀린다. `rotate()` 는 새 키를 만들고 옛 키를 JWKS 에서 뺀다.
    """

    def __init__(
        self,
        iss: str,
        jwks_uri: str,
        *,
        audience: str,
        tenant_claim: str = "tenant",
        net: FakeNetwork | None = None,
    ) -> None:
        self.iss, self.jwks_uri, self.audience = iss, jwks_uri, audience
        self.tenant_claim = tenant_claim
        self.net = net or FakeNetwork()
        self.serving = True
        self._serial = 0
        self.rotate()
        _serve(self.net, jwks_uri, self._jwks_handler)

    @property
    def network(self) -> Network:
        return self.net.network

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
            "jti": ids.token_hex(8),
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
        # PyJWT 는 `typ` 을 안 주면 `JWT` 를 채우므로, 헤더에 없게 하려면 None 을 명시한다.
        headers: dict[str, str | None] = {"kid": self.kid, "typ": typ or None}
        return jwt.encode(claims, self.key, algorithm="EdDSA", headers=headers)

    def _jwks_handler(self, request: Request) -> FakeReply:
        if not self.serving:
            return FakeReply(fail="connect", reason="가짜 IdP 내려감")
        return _reply(200, self.jwks())


class FakeOidcIssuer:
    """가짜 설정 OIDC 발급자(`type: "oidc"` 제공자 시험) — 발견 문서·authorize 사람 쪽·토큰
    끝점·JWKS 를 관문 `FakeNetwork` 위에서 낸다. `id_token_alg`(`RS256` 기본·`EdDSA`)의 **시험
    전용 고정 키**(RSA 또는 `fixed_ed25519_pem` 의 Ed25519)로 ID 토큰을 서명하고, JWKS 는 그
    공개키를, 발견 문서의 `id_token_signing_alg_values_supported` 는 그 값을 낸다.

    `config(**덮기)` 가 `AUTH["PROVIDERS"][이름]` 에 넣을 dict 다(`discover=True` 면 끝점
    주소는 뺀다 — 발견 문서에서 읽게). 코드 1회·클라이언트·`client_secret`·`redirect_uri`·
    PKCE S256 을 실제 발급자처럼 검사한다.

    한 번만 쓰는 조작(`tamper`) — 다음 응답 하나를 바꾼다: `discovery`(문서 키 → 값, `None` 은
    지움), `id_token`(클레임, `None` 은 지움), `id_token_alg`(`HS256`·`none`·`EdDSA` —
    `EdDSA` 는 JWKS 에 없는 일회용 키), `bad_signature`(참이면 서명 첫 글자를 바꾼다),
    `id_token_exp_offset`(초), `network_down`(연결 실패).
    """

    def __init__(
        self,
        issuer: str,
        client_id: str,
        client_secret: str,
        *,
        net: FakeNetwork | None = None,
        id_token_alg: str = "RS256",
    ) -> None:
        if id_token_alg not in OIDC_ID_TOKEN_ALGS:
            raise ValueError(f"id_token_alg 는 {'·'.join(OIDC_ID_TOKEN_ALGS)} 중 하나")
        self.id_token_alg = id_token_alg
        self.issuer, self.client_id, self.client_secret = issuer, client_id, client_secret
        self.base = issuer.rstrip("/")
        self.authorize_url = f"{self.base}/oauth/authorize"
        self.token_url = f"{self.base}/oauth/token"
        self.jwks_uri = f"{self.base}/jwks.json"
        self.discovery_url = f"{self.base}/.well-known/openid-configuration"
        self.net = net or FakeNetwork()
        self.key = fixed_rsa_key()
        # 서명 키·kid·JWKS 의 공개키 — 모두 시험 전용 고정 값이다.
        self._signing_key: RSAPrivateKey | Ed25519PrivateKey = self.key
        self._kid = TEST_RSA_KID
        self._public_jwk = rsa_public_jwk(self.key, TEST_RSA_KID)
        if id_token_alg == "EdDSA":
            private = serialization.load_pem_private_key(fixed_ed25519_pem(), password=None)
            assert isinstance(private, Ed25519PrivateKey)
            self._signing_key, self._kid = private, TEST_ED25519_KID
            jwk = jwt.get_algorithm_by_name("EdDSA").to_jwk(private.public_key(), as_dict=True)
            self._public_jwk = {
                **cast(dict[str, str], jwk),
                "kid": TEST_ED25519_KID,
                "alg": "EdDSA",
                "use": "sig",
            }
        self.codes: dict[str, _Grant] = {}
        self.tamper: dict[str, object] = {}
        # 발견 문서의 `end_session_endpoint`(RP-Initiated Logout). `None` 이면 문서에 없다.
        self.end_session_endpoint: str | None = None
        _serve(self.net, self.discovery_url, self._discovery_handler)
        _serve(self.net, self.token_url, self._token_handler)
        _serve(self.net, self.jwks_uri, self._jwks_handler)

    @property
    def network(self) -> Network:
        return self.net.network

    @property
    def calls(self) -> list[Request]:
        return self.net.calls

    def config(self, *, discover: bool = False, **extra: object) -> dict[str, object]:
        provider: dict[str, object] = {
            "type": "oidc",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "issuer": self.issuer,
        }
        if not discover:
            provider |= {
                "authorize_url": self.authorize_url,
                "token_url": self.token_url,
                "jwks_uri": self.jwks_uri,
            }
        return provider | extra

    def authorize(
        self, url: str, *, sub: str, email: str = "", name: str = "", deny: bool = False
    ) -> dict[str, str]:
        """authorize 주소를 받아 콜백 질의(`code`·`state` 또는 `error`)를 돌려준다."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        state = query.get("state", "")
        challenge = query.get("code_challenge", "")
        if (
            not url.startswith(self.authorize_url + "?")
            or query.get("client_id") != self.client_id
            or query.get("response_type") != "code"
            or "openid" not in query.get("scope", "").split()
            or not challenge
            or query.get("code_challenge_method") != "S256"
        ):
            return {"error": "invalid_request", "state": state}
        if deny:
            return {"error": "access_denied", "state": state}
        code = ids.token_urlsafe(16)
        self.codes[code] = _Grant(
            "oidc",
            self.client_id,
            query.get("redirect_uri", ""),
            challenge,
            query.get("nonce", ""),
            sub,
            email,
            name,
        )
        return {"code": code, "state": state}

    # ── 서버 쪽(FakeNetwork 경로) ──

    def _down(self) -> bool:
        return bool(self.tamper.pop("network_down", False))

    def _discovery_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        document: dict[str, object] = {
            "issuer": self.issuer,
            "authorization_endpoint": self.authorize_url,
            "token_endpoint": self.token_url,
            "jwks_uri": self.jwks_uri,
            "response_types_supported": ["code"],
            "id_token_signing_alg_values_supported": [self.id_token_alg],
        }
        if self.end_session_endpoint is not None:
            document["end_session_endpoint"] = self.end_session_endpoint
        for key, value in cast(Mapping[str, object], self.tamper.pop("discovery", {})).items():
            if value is None:
                document.pop(key, None)
            else:
                document[key] = value
        return _reply(200, document)

    def _jwks_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        return _reply(200, {"keys": [self._public_jwk]})

    def _token_handler(self, request: Request) -> FakeReply:
        if self._down():
            return FakeReply(fail="connect")
        form = dict(urllib.parse.parse_qsl(request.body.decode()))
        grant = self.codes.pop(form.get("code", ""), None)
        if (
            form.get("client_id") != self.client_id
            or form.get("client_secret") != self.client_secret
        ):
            return _reply(401, {"error": "invalid_client"})
        if (
            grant is None
            or form.get("redirect_uri") != grant.redirect_uri
            or form.get("grant_type") != "authorization_code"
        ):
            return _reply(400, {"error": "invalid_grant"})
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != grant.challenge:
            return _reply(400, {"error": "invalid_grant"})
        body = {
            "access_token": ids.token_urlsafe(24),
            "token_type": "Bearer",
            "expires_in": 600,
            "id_token": self._id_token(grant),
        }
        return _reply(200, body)

    def _id_token(self, grant: _Grant) -> str:
        at = int(now().timestamp())
        offset = self.tamper.pop("id_token_exp_offset", 3600)
        claims: dict[str, object] = {
            "iss": self.issuer,
            "aud": grant.client_id,
            "sub": grant.sub,
            "email": grant.email,
            "name": grant.name,
            "nonce": grant.nonce,
            "iat": at,
            "exp": at + cast(int, offset),
        }
        for key, value in cast(Mapping[str, object], self.tamper.pop("id_token", {})).items():
            if value is None:
                claims.pop(key, None)
            else:
                claims[key] = value
        headers = {"kid": self._kid}
        alg = self.tamper.pop("id_token_alg", None)
        if alg == "HS256":  # 공개키(JWK `n`·`x`)를 HMAC 비밀로 쓴 알고리즘 혼동
            secret = self._public_jwk.get("n") or self._public_jwk["x"]
            return jwt.encode(claims, secret, algorithm="HS256", headers=headers)
        if alg == "none":
            return jwt.encode(claims, "", algorithm="none", headers=headers)
        if alg == "EdDSA":
            return jwt.encode(
                claims, Ed25519PrivateKey.generate(), algorithm="EdDSA", headers=headers
            )
        token = jwt.encode(claims, self._signing_key, algorithm=self.id_token_alg, headers=headers)
        if self.tamper.pop("bad_signature", False):
            head, _, signature = token.rpartition(".")
            flipped = "A" if signature[0] != "A" else "B"
            return f"{head}.{flipped}{signature[1:]}"
        return token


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
    verifier = verifier or ids.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def recorded_cimd(recorded: Path, *, address: str = "160.79.104.10") -> SafeFetcher:
    """녹화한 CIMD 문서(`spec/vectors/auth/cimd/*.json`)를 내주는 `SafeFetcher`.

    `FakeNetwork` 가 문서 주소의 호스트를 공개 주소 `address` 로 풀고 녹화본을 재생한다 — 관문의
    검사는 실제 전송기 그대로 거친다. 모르는 호스트는 해석 실패(`dns`).
    """
    recorded_doc = json.loads(recorded.read_text())
    source = str(recorded_doc["source"])
    net = FakeNetwork({urllib.parse.urlsplit(source).hostname or "": [address]})
    net.reply(
        source,
        status=int(recorded_doc["status"]),
        headers={k: str(v) for k, v in recorded_doc["headers"].items()},
        body=json.dumps(recorded_doc["body"]).encode(),
    )
    return SafeFetcher(net.public())
