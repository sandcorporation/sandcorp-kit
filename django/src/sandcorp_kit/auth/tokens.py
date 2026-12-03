"""액세스 토큰 검증 — authkit `validate_access_token`(T1–T10) 이식(spec/modules/auth.md).

authkit 과 다른 점: issuer 가 하나가 아니라 설정의 허용 목록(`TRUSTED_ISSUERS`)이고, 샌드코프 계정
규칙(`acct`·`amr`)을 모른다. 검증 순서: 헤더(`typ`·`alg`·`kid`) → issuer 허용 목록(서명 전, 서명
안 된 `iss` 로 JWKS 를 고르기만 한다) → JWKS 키로 서명 → 필수 클레임·타입 → `iss`·`aud` 정확히 같음
→ `exp`·`nbf`(있으면, 30초 여유) → 확장 검사(`checks`, K10 `gv`·회수 키 등).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

import jwt
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.auth.conf import RESOURCE_SERVER, auth_settings, modes
from sandcorp_kit.auth.jwks import jwks_cache
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.scopes import covers, covers_all, is_pattern

EXP_LEEWAY_SECONDS = 30
ACCESS_TOKEN_TYP = "at+jwt"
# 기계 토큰(인증 서버, `client_credentials`): `sub` = `client:<client_id>`, `acct` = `machine`.
MACHINE_SUB_PREFIX = "client:"
ACCOUNT_KIND_CLAIM = "acct"
MACHINE_ACCOUNT = "machine"
# RFC 6750 3 `scope-token` — 공백·`"`·`\\`·비 ASCII 는 이스케이프하는 길이 없다(값에 둘 수 없다).
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]+")
REQUIRED_CLAIMS = ("iss", "sub", "aud", "exp", "iat", "jti", "client_id")


class TokenRejected(Exception):
    """401 `invalid_token`. `reason` 은 보안 기록용 짧은 이름(토큰 값을 담지 않는다)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class TrustedIssuer:
    iss: str
    jwks_uri: str
    audience: str
    tenant_claim: str = "tenant"
    algorithms: tuple[str, ...] = ("EdDSA", "RS256")
    # 허용하는 헤더 `typ`(소문자·`application/` 뗀 꼴). 비어 있으면 `typ` 헤더를 보지 않는다.
    typ: tuple[str, ...] = (ACCESS_TOKEN_TYP,)
    # False 면 `nbf` 를 보지 않는다(`nbf` 를 안 넣는 발급자의 계약). 기본은 있으면 검사.
    check_nbf: bool = True
    # 키트 자신의 인가 서버: JWKS 를 HTTP 로 받지 않고 키 표에서 바로 읽는다(회수 유예 0).
    key_source: Callable[[str], jwt.PyJWK | None] | None = field(default=None, compare=False)
    # 발급자 스코프 문자열 → 키트 스코프 패턴(평면 스코프를 `<자원>.<동작>` 으로). 이 발급자에만.
    scope_map: Mapping[str, tuple[str, ...]] = field(default_factory=dict, compare=False)
    # 보호 자원 메타데이터·`WWW-Authenticate` 에 알리는 **발급자 쪽** 스코프 이름.
    scopes_supported: tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        # 예전 모양(`typ="at+jwt"`)이나 대소문자 섞인 값이 와도 `in` 이 부분 문자열 검사로 빠지지
        # 않게 설정과 같은 규칙(`parse_typ`)으로 읽는다. 빈 튜플은 `typ` 을 안 본다는 뜻 그대로.
        if self.typ != ():
            object.__setattr__(self, "typ", parse_typ(self.typ))

    def accepts_typ(self, header_typ: object) -> bool:
        """헤더 `typ` 이 허용 값 중 하나인가(대소문자 무시, `application/` 접두 허용)."""
        if not self.typ:
            return True
        return isinstance(header_typ, str) and normalize_typ(header_typ) in self.typ

    @property
    def local(self) -> bool:
        return self.key_source is not None

    def effective_scopes(self, raw: frozenset[str]) -> frozenset[str]:
        """`scope_map` 을 한 번 적용한 실효 스코프. 매핑 없는 스코프는 그대로 둔다."""
        if not self.scope_map:
            return raw
        mapped: set[str] = set()
        for scope in raw:
            mapped.update(self.scope_map.get(scope, (scope,)))
        return frozenset(mapped)

    def outside_scope(self, wanted: str) -> str | None:
        """키트 스코프 `wanted` 를 이 발급자에게 청할 때의 이름. 하나로 못 정하면 None.

        `scope_map`·`scopes_supported` 가 둘 다 없으면 이름이 같다. 있으면 알린 이름
        (`scopes_supported`, 없으면 `scope_map` 키) 가운데 `wanted` 를 덮는 가장 좁은 것 하나."""
        if not self.scope_map and not self.scopes_supported:
            return wanted
        effective = {
            name: self.scope_map.get(name, (name,))
            for name in self.scopes_supported or self.scope_map
            if is_scope_token(name)
        }
        found = [name for name, held in effective.items() if covers(held, wanted)]
        narrowest = [
            name
            for name in found
            if not any(
                covers_all(effective[name], effective[other])
                and not covers_all(effective[other], effective[name])
                for other in found
            )
        ]
        return narrowest[0] if len(narrowest) == 1 else None


def is_scope_token(value: object) -> bool:
    """`WWW-Authenticate` 의 `scope="…"` 에 그대로 실을 수 있는 이름인가(RFC 6750 3)."""
    return isinstance(value, str) and _SCOPE_TOKEN.fullmatch(value) is not None


def scope_names(raw: object) -> list[str]:
    """설정·코드가 준 목록에서 응답에 실을 수 있는 이름만 — 목록이 아니면(문자열 포함) 빈 목록."""
    if isinstance(raw, str | Mapping) or not isinstance(raw, Collection):
        return []
    return [cast(str, name) for name in raw if is_scope_token(name)]


def parse_local_scopes(raw: object) -> None:
    """`AUTH["SCOPES"]` 는 `scope-token` 문자열의 목록이다. 틀리면 `ImproperlyConfigured`."""
    if isinstance(raw, str | Mapping) or not isinstance(raw, Collection):
        raise ImproperlyConfigured("AUTH['SCOPES'] 는 스코프 이름 목록이어야 한다")
    bad = [v for v in raw if not is_scope_token(v)]
    if bad:
        raise ImproperlyConfigured(
            f"AUTH['SCOPES'] 의 이름에는 공백·따옴표·역슬래시·비 ASCII 를 둘 수 없다: {bad!r}"
        )


def cimd_scope_names(raw: object) -> list[str]:
    """`AUTH["CIMD_SCOPES"]` 에서 CIMD 클라이언트에게 허용할 값만 — 스코프 패턴과 `openid`. 목록이
    아니면(문자열·Mapping 포함) 빈 목록이다: 문자열을 글자로 펼치면 `*` 하나가 전부를 연다."""
    if isinstance(raw, str | Mapping) or not isinstance(raw, Collection):
        return []
    return [v for v in raw if isinstance(v, str) and (v == "openid" or is_pattern(v))]


def parse_cimd_scopes(raw: object) -> None:
    """`AUTH["CIMD_SCOPES"]` 는 스코프 패턴(또는 `openid`)의 목록이다. 틀리면
    `ImproperlyConfigured`."""
    if isinstance(raw, str | Mapping) or not isinstance(raw, Collection):
        raise ImproperlyConfigured("AUTH['CIMD_SCOPES'] 는 스코프 패턴 목록이어야 한다")
    bad = [v for v in raw if not cimd_scope_names([v])]
    if bad:
        raise ImproperlyConfigured(
            f"AUTH['CIMD_SCOPES'] 는 '<자원>.<동작>'·'<자원>.*'·'*'·'openid' 만: {bad!r}"
        )


def parse_scopes_supported(raw: object) -> tuple[str, ...]:
    """`TRUSTED_ISSUERS[i]["scopes_supported"]` 읽기: 없으면 빈 튜플, `scope-token` 문자열 목록만.
    틀리면 `ImproperlyConfigured`."""
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, Sequence):
        raise ImproperlyConfigured("scopes_supported 는 스코프 이름 목록이어야 한다")
    bad = [v for v in raw if not is_scope_token(v)]
    if bad:
        raise ImproperlyConfigured(
            f"scopes_supported 의 이름에는 공백·따옴표·역슬래시·비 ASCII 를 둘 수 없다: {bad!r}"
        )
    return tuple(dict.fromkeys(cast(Sequence[str], raw)))


def normalize_typ(value: str) -> str:
    return value.lower().removeprefix("application/")


def parse_typ(raw: object) -> tuple[str, ...]:
    """`TRUSTED_ISSUERS[i]["typ"]` 읽기: 없으면 `at+jwt`(RFC 9068), 문자열 하나 또는 비어 있지 않은
    문자열 목록, `""` 는 `typ` 을 보지 않는다. 틀리면 `ImproperlyConfigured`."""
    if raw is None:
        return (ACCESS_TOKEN_TYP,)
    if isinstance(raw, str):
        return (normalize_typ(raw),) if raw else ()
    if not isinstance(raw, Sequence) or not raw or not all(isinstance(v, str) and v for v in raw):
        raise ImproperlyConfigured("typ 은 문자열 또는 비어 있지 않은 문자열 목록이어야 한다")
    return tuple(dict.fromkeys(normalize_typ(v) for v in cast(Sequence[str], raw)))


def parse_check_nbf(raw: object) -> bool:
    """`TRUSTED_ISSUERS[i]["check_nbf"]` 읽기: 없으면 True, 불리언만. 틀리면 설정 오류."""
    if raw is None:
        return True
    if not isinstance(raw, bool):
        raise ImproperlyConfigured("check_nbf 는 true 또는 false 여야 한다")
    return raw


def parse_scope_map(raw: object) -> dict[str, tuple[str, ...]]:
    """`TRUSTED_ISSUERS[i]["scope_map"]` 읽기. 키는 발급자가 정한 문자열(공백 없는 비어 있지 않은
    문자열), 값은 키트 스코프 패턴 하나 또는 목록. 틀리면 `ImproperlyConfigured`."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ImproperlyConfigured("scope_map 은 dict 여야 한다")
    parsed: dict[str, tuple[str, ...]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key or key.split() != [key]:
            raise ImproperlyConfigured(f"scope_map 키는 공백 없는 문자열이어야 한다: {key!r}")
        values = (value,) if isinstance(value, str) else value
        if not isinstance(values, Sequence) or not values:
            raise ImproperlyConfigured(
                f"scope_map[{key!r}] 는 스코프 패턴(문자열 또는 목록)이어야 한다"
            )
        bad = [v for v in values if not isinstance(v, str) or not is_pattern(v)]
        if bad:
            raise ImproperlyConfigured(f"scope_map[{key!r}] 에 스코프 패턴이 아닌 값: {bad!r}")
        parsed[key] = tuple(dict.fromkeys(cast(Sequence[str], values)))
    return parsed


@dataclass(frozen=True, slots=True)
class AccessToken:
    issuer: TrustedIssuer
    sub: str
    client_id: str
    # 매핑(`scope_map`)이 끝난 실효 스코프. 발급자가 준 원본은 `raw_scopes`.
    scopes: frozenset[str]
    raw_scopes: frozenset[str]
    jti: str
    iat: int
    exp: int
    kid: str
    tenant: str | None
    claims: Mapping[str, object] = field(repr=False)

    @property
    def is_client(self) -> bool:
        """사람 없는 클라이언트 토큰(`client_credentials`). `client_id` 클레임이 비지 않았고

        - `sub` = `client:` + `client_id`(인증 서버의 기계 토큰), 또는
        - `sub` = `client_id`(RFC 9068 §2.2 를 그대로 따르는 발급자)

        일 때만이다. `client:` 로 시작하는 `sub` 라도 뒤 값이 `client_id` 와 다르면 사람 `sub` 로
        본다(사칭 불가). `acct` 클레임이 있고 `machine` 이 아니면(`member` 등) 클라이언트가 아니다.
        """
        if not self.client_id:
            return False
        acct = self.claims.get(ACCOUNT_KIND_CLAIM)
        if acct is not None and acct != MACHINE_ACCOUNT:
            return False
        return self.sub in (self.client_id, MACHINE_SUB_PREFIX + self.client_id)


type TokenCheck = Callable[[AccessToken], None]
"""검증을 통과한 토큰에 더 거는 검사. 거부는 `TokenRejected`."""

_checks: list[TokenCheck] = []


def register_check(check: TokenCheck) -> TokenCheck:
    """확장 검사 등록(K10 인가 서버가 자기 토큰의 `gv`·회수 키를 본다)."""
    if check not in _checks:
        _checks.append(check)
    return check


def trusted_issuers() -> list[TrustedIssuer]:
    # 외부 issuer 는 `resource_server` 모드에서만 믿는다. 키트 자신은 `_extra_issuers`(인가 서버).
    raw = auth_settings().trusted_issuers if RESOURCE_SERVER in modes() else []
    issuers = []
    for entry in cast(Sequence[Mapping[str, object]], raw):
        algorithms = entry.get("algorithms", ("EdDSA", "RS256"))
        issuers.append(
            TrustedIssuer(
                iss=str(entry["iss"]),
                jwks_uri=str(entry["jwks_uri"]),
                audience=str(entry["audience"]),
                tenant_claim=str(entry.get("tenant_claim", "tenant")),
                algorithms=tuple(cast(Sequence[str], algorithms)),
                typ=parse_typ(entry.get("typ")),
                check_nbf=parse_check_nbf(entry.get("check_nbf")),
                scope_map=parse_scope_map(entry.get("scope_map")),
                scopes_supported=parse_scopes_supported(entry.get("scopes_supported")),
            )
        )
    extra = (issuer() for issuer in _extra_issuers)
    return issuers + [issuer for issuer in extra if issuer is not None]


_extra_issuers: list[Callable[[], TrustedIssuer | None]] = []


def register_issuer(source: Callable[[], TrustedIssuer | None]) -> None:
    """설정 밖의 issuer(키트 자신의 인가 서버). `source` 가 None 을 내면 그 issuer 는 없다."""
    if source not in _extra_issuers:
        _extra_issuers.append(source)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_access_token(token: str, *, audience: str | None = None) -> AccessToken:
    """검증한 토큰 또는 `TokenRejected`. `audience` 를 주면 issuer 설정의 값 대신 그것과 비교한다
    (MCP 처럼 자원마다 `aud` 가 다를 때)."""
    try:
        header = jwt.get_unverified_header(token)
        unverified = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError as error:
        raise TokenRejected("malformed") from error
    issuer = next((i for i in trusted_issuers() if i.iss == unverified.get("iss")), None)
    if issuer is None:
        raise TokenRejected("untrusted_issuer")
    if not issuer.accepts_typ(header.get("typ")):
        raise TokenRejected("typ")
    kid, alg = header.get("kid"), header.get("alg")
    if alg not in issuer.algorithms or not isinstance(kid, str):
        raise TokenRejected("alg")
    if issuer.key_source is not None:
        key = issuer.key_source(kid)
    else:
        key = jwks_cache(issuer.jwks_uri, issuer=issuer.iss).key_for(kid)
    if key is None or key.algorithm_name != alg:
        raise TokenRejected("unknown_kid")
    try:
        claims: dict[str, object] = jwt.decode(
            token,
            key,
            algorithms=[str(alg)],
            options={
                "require": list(REQUIRED_CLAIMS),
                "verify_aud": False,
                "verify_iss": False,
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
            },
        )
    except jwt.MissingRequiredClaimError as error:
        raise TokenRejected("claims") from error
    except jwt.PyJWTError as error:
        raise TokenRejected("signature") from error
    sub, client_id, jti = claims["sub"], claims["client_id"], claims["jti"]
    scope = claims.get("scope", "")
    iat, exp = claims["iat"], claims["exp"]
    tenant = claims.get(issuer.tenant_claim)
    if not (
        isinstance(sub, str)
        and sub
        and isinstance(client_id, str)
        and isinstance(jti, str)
        and isinstance(scope, str)
        and _is_int(iat)
        and _is_int(exp)
        and (tenant is None or isinstance(tenant, str))
        and (not issuer.check_nbf or "nbf" not in claims or _is_int(claims["nbf"]))
    ):
        raise TokenRejected("claims")
    if claims["iss"] != issuer.iss:
        raise TokenRejected("issuer")
    if claims["aud"] != (audience or issuer.audience):  # 문자열로 정확히 같아야 한다
        raise TokenRejected("audience")
    if now().timestamp() > cast(int, exp) + EXP_LEEWAY_SECONDS:
        raise TokenRejected("expired")
    if (
        issuer.check_nbf
        and "nbf" in claims
        and now().timestamp() + EXP_LEEWAY_SECONDS < cast(int, claims["nbf"])
    ):
        raise TokenRejected("not_yet_valid")
    raw_scopes = frozenset(scope.split())
    access = AccessToken(
        issuer=issuer,
        sub=sub,
        client_id=client_id,
        scopes=issuer.effective_scopes(raw_scopes),
        raw_scopes=raw_scopes,
        jti=jti,
        iat=cast(int, iat),
        exp=cast(int, exp),
        kid=kid,
        tenant=tenant,
        claims=claims,
    )
    for check in _checks:
        check(access)
    return access
