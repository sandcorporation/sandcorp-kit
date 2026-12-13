"""소셜 로그인·외부 신원 연결(spec/modules/auth.md 「소셜 로그인」).

authkit `login`(state·PKCE·nonce·600초 시도·`exchange_code`·`verify_id_token`) 이식. 제공자마다
기능을 선언한다(`ProviderCaps`) — 구글은 OIDC(ID 토큰 RS256), 카카오는 OAuth + 사용자 API(PKCE),
네이버는 OAuth + `/v1/nid/me`(state 만).

흐름: `start`(시도를 세션에 두고 authorize 주소) → 제공자 → `finish`(콜백 검사 → 토큰 교환 → ID 토큰
또는 프로필 API → `SocialProfile`) → `sign_in` 또는 `link`.

바깥 호출은 제공자마다 관문 `configured` 전송기 하나(core.md 「안전한 외부 HTTP」):
`client_secret` 은 토큰 요청에만 폼 칸으로, 액세스 토큰은 사용자 정보 끝점에만 bearer 로 실린다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

import jwt
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils.module_loading import import_string

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth import end_session, session
from sandcorp_kit.auth.conf import auth_settings
from sandcorp_kit.auth.discovery import Discovery, DiscoveryFailed, discover
from sandcorp_kit.auth.errors import (
    IdentityInUse,
    IdentityNotLinked,
    LastIdentity,
    SocialLoginFailed,
    UnknownProvider,
)
from sandcorp_kit.auth.jwks import jwks_cache
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import network, read_json
from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import KitError, NotFound
from sandcorp_kit.core.outbound import (
    FormField,
    Limits,
    OutboundFailed,
    OutboundRefused,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.core.redirect import safe_next
from sandcorp_kit.core.reverse import kit_reverse

if TYPE_CHECKING:
    from django.contrib.auth.models import User as AbstractBaseUser

logger = logging.getLogger(__name__)

ATTEMPT_MAX_AGE_SECONDS = 600
EXP_LEEWAY_SECONDS = 30
_ATTEMPT = "kit_auth.social"

type Intent = Literal["login", "link"]
type RejectReason = Literal[
    "config", "discovery", "state", "expired", "denied", "exchange", "token", "profile"
]

# 설정 OIDC 제공자의 ID 토큰 알고리즘 허용 목록 — JWKS 가 받는 키 종류(`jwks._KEY_ALGS`)와 같다.
# `none`·HS 계열은 여기 없으므로 설정으로도 켤 수 없다.
OIDC_ID_TOKEN_ALGS = ("RS256", "EdDSA")


@dataclass(frozen=True, slots=True)
class ProviderCaps:
    oidc: bool
    pkce: bool
    nonce: bool


@dataclass(frozen=True, slots=True)
class SocialProfile:
    provider: str
    sub: str
    email: str = ""
    email_verified: bool = False
    display_name: str = ""
    # OIDC 제공자만: 검증한 ID 토큰의 `iss`. 앱의 허용 훅이 (발급자, sub) 로 판정한다.
    issuer: str = ""


type ProfileParser = Callable[[Mapping[str, object]], SocialProfile]


@dataclass(frozen=True, slots=True)
class Provider:
    name: str
    caps: ProviderCaps
    authorize_url: str
    token_url: str
    scope: str = ""
    # OIDC 만.
    # 설정 OIDC 제공자(`type: "oidc"`): 연결에 발급자를 못 박는다(`SocialProfile.issuer`).
    pin_issuer: bool = False
    issuers: tuple[str, ...] = ()
    jwks_uri: str = ""
    # ID 토큰 헤더 `alg`·JWKS 키·검증 허용 목록이 모두 이 한 값을 따른다.
    id_token_alg: str = "RS256"
    # 설정 OIDC 제공자만: 로그아웃 때 제공자 세션도 끝내려고 돌려줄 주소를 적었나(쓸 수 있는 값만,
    # 글자 그대로). 비어 있으면 ID 토큰을 세션에 두지도 않는다.
    post_logout_redirect_uri: str = ""
    # OIDC 가 아닌 제공자만.
    userinfo_url: str = ""
    parse_profile: ProfileParser | None = None
    # 토큰 요청에 state 를 함께 보낸다(네이버).
    token_state: bool = False


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value) if isinstance(value, dict) else {}


def kakao_profile(body: Mapping[str, object]) -> SocialProfile:
    """`GET /v2/user/me` — `id`(회원번호, 정수)가 없으면 `ValueError`."""
    sub = body.get("id")
    if not isinstance(sub, int) or isinstance(sub, bool):
        raise ValueError("id 없음")
    account = _mapping(body.get("kakao_account"))
    nickname = _str(_mapping(account.get("profile")).get("nickname")) or _str(
        _mapping(body.get("properties")).get("nickname")
    )
    verified = account.get("is_email_valid") is True and account.get("is_email_verified") is True
    return SocialProfile("kakao", str(sub), _str(account.get("email")), verified, nickname)


def naver_profile(body: Mapping[str, object]) -> SocialProfile:
    """`GET /v1/nid/me` — `resultcode` 가 `"00"` 이고 `response.id` 가 있어야 한다.
    네이버는 이메일 확인 여부를 주지 않으므로 `email_verified` 는 거짓."""
    response = _mapping(body.get("response"))
    sub = _str(response.get("id"))
    if body.get("resultcode") != "00" or not sub:
        raise ValueError("resultcode 또는 response.id 없음")
    name = _str(response.get("nickname")) or _str(response.get("name"))
    return SocialProfile("naver", sub, _str(response.get("email")), False, name)


PRESETS: dict[str, Provider] = {
    "google": Provider(
        "google",
        ProviderCaps(oidc=True, pkce=True, nonce=True),
        authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        scope="openid email profile",
        issuers=("https://accounts.google.com", "accounts.google.com"),
        jwks_uri="https://www.googleapis.com/oauth2/v3/certs",
    ),
    "kakao": Provider(
        "kakao",
        ProviderCaps(oidc=False, pkce=True, nonce=False),
        authorize_url="https://kauth.kakao.com/oauth/authorize",
        token_url="https://kauth.kakao.com/oauth/token",
        userinfo_url="https://kapi.kakao.com/v2/user/me",
        parse_profile=kakao_profile,
    ),
    "naver": Provider(
        "naver",
        ProviderCaps(oidc=False, pkce=False, nonce=False),
        authorize_url="https://nid.naver.com/oauth2.0/authorize",
        token_url="https://nid.naver.com/oauth2.0/token",
        userinfo_url="https://openapi.naver.com/v1/nid/me",
        parse_profile=naver_profile,
        token_state=True,
    ),
}


@dataclass(frozen=True, slots=True)
class Client:
    """설정 `PROVIDERS[<이름>]` 과 프리셋을 합친 것."""

    provider: Provider
    client_id: str
    client_secret: str
    redirect_uri: str


def client_for(request: HttpRequest, name: str) -> Client:
    providers = _mapping(auth_settings().providers)
    config = _mapping(providers.get(name))
    if not config:
        raise UnknownProvider(f"소셜 제공자 {name!r} 가 설정에 없다")
    if "type" in config:
        provider = _oidc_provider(name, config)
    else:
        preset = PRESETS.get(name)
        if preset is None:
            raise UnknownProvider(f"소셜 제공자 {name!r} 가 설정에 없다")
        provider = preset
    redirect = _str(config.get("redirect_uri")) or request.build_absolute_uri(
        kit_reverse("kit-auth-social-callback", args=[name], request=request)
    )
    return Client(
        provider, _str(config.get("client_id")), _str(config.get("client_secret")), redirect
    )


def _oidc_provider(name: str, config: Mapping[str, object]) -> Provider:
    """설정 `{"type": "oidc", "issuer", ...}` 로 선언한 OIDC 제공자. `authorize_url`·`token_url`·
    `jwks_uri` 중 빠진 것은 발견 문서(`<issuer>/.well-known/openid-configuration`)에서 읽는다 —
    발견이 실패하면 닫힌다(`discovery`). ID 토큰 알고리즘은 `_id_token_alg` 가 정한다. 검증은
    구글과 같은 `_verify_id_token` 한 길이다."""
    if config.get("type") != "oidc" or name in PRESETS:
        raise UnknownProvider(f"소셜 제공자 {name!r} 의 type 을 모른다")
    issuer = _str(config.get("issuer"))
    configured = config.get("id_token_alg")
    scope = _str(config.get("scope")) or "openid"
    bad_alg = configured not in (None, "", *OIDC_ID_TOKEN_ALGS)  # 점검 E010 과 같은 「비움」
    if not issuer or bad_alg or "openid" not in scope.split():
        raise _reject("config", name)
    urls = {k: _str(config.get(k)) for k in ("authorize_url", "token_url", "jwks_uri")}
    found = None
    if not all(urls.values()):
        try:
            found = discover(issuer)
        except DiscoveryFailed as error:
            raise _reject("discovery", name) from error
        urls["authorize_url"] = urls["authorize_url"] or found.authorization_endpoint
        urls["token_url"] = urls["token_url"] or found.token_endpoint
        urls["jwks_uri"] = urls["jwks_uri"] or found.jwks_uri
    return Provider(
        name,
        ProviderCaps(oidc=True, pkce=True, nonce=True),
        authorize_url=urls["authorize_url"],
        token_url=urls["token_url"],
        scope=scope,
        pin_issuer=True,
        issuers=(issuer,),
        jwks_uri=urls["jwks_uri"],
        id_token_alg=_id_token_alg(name, _str(configured), found),
        post_logout_redirect_uri=end_session.post_logout_uri(config),
    )


# 발견 문서에 대한 경고를 이미 남긴 문서. 열쇠는 설정에서만 와 늘지 않는다.
_warned: dict[tuple[str, str, str], Discovery] = {}


def _first_warning(name: str, configured: str, found: Discovery) -> bool:
    """발견 문서를 받을 때마다 한 번 — 시작·콜백이 캐시의 같은 문서를 다시 읽어도 남기지 않는다."""
    key = (name, configured, found.issuer)
    if _warned.get(key) is found:
        return False
    _warned[key] = found
    return True


def _id_token_alg(name: str, configured: str, found: Discovery | None) -> str:
    """설정값이 있으면 그 값만 쓴다(발견 문서의 목록에 없으면 경고). 비었으면 발견 문서의
    `id_token_signing_alg_values_supported` 에 있는 값을 `OIDC_ID_TOKEN_ALGS` 순서로 고른다(RS256
    먼저 — 광고 순서는 보지 않는다). 겹치는 값이 없으면 거부(`discovery`). 발견 문서를 읽지 않았거나
    (끝점 셋을 설정으로 줌) 문서에 그 필드가 없으면 RS256(필드 없음은 경고)."""
    advertised = None if found is None else found.id_token_algs
    if configured:
        if (
            found is not None
            and advertised is not None
            and configured not in advertised
            and _first_warning(name, configured, found)
        ):
            logger.warning(
                "OIDC 제공자 %r: 설정 id_token_alg=%s 가 발견 문서의 "
                "id_token_signing_alg_values_supported=%r 에 없다 — 설정값을 쓴다",
                name,
                configured,
                advertised[:10],
            )
        return configured
    if found is None:
        return "RS256"
    if advertised is None:
        if _first_warning(name, configured, found):
            logger.warning(
                "OIDC 제공자 %r: 발견 문서에 id_token_signing_alg_values_supported 가 없어 "
                "RS256 으로 검증한다 — 다르면 설정 id_token_alg 를 적는다",
                name,
            )
        return "RS256"
    for alg in OIDC_ID_TOKEN_ALGS:
        if alg in advertised:
            return alg
    if _first_warning(name, configured, found):
        logger.warning(
            "OIDC 제공자 %r: 발견 문서의 id_token_signing_alg_values_supported=%r 에 지원하는 "
            "알고리즘(%s)이 없어 로그인을 거부한다",
            name,
            advertised[:10],
            "·".join(OIDC_ID_TOKEN_ALGS),
        )
    raise _reject("discovery", name, detail="no_common_id_token_alg")


def transmitter_for(client: Client) -> Transmitter:
    """제공자 전송기 — 출처는 토큰·사용자 정보 끝점, 한도 `Limits.API`. `client_secret` 은 토큰
    요청(POST 그 경로)에만, bearer 는 사용자 정보 요청(GET 그 경로)에만 실린다."""
    provider = client.provider
    token = parse(provider.token_url)
    origins = {token.origin}
    bearer_to: list[Target] = []
    if provider.userinfo_url:
        userinfo = parse(provider.userinfo_url)
        origins.add(userinfo.origin)
        bearer_to.append(Target(userinfo.origin, "GET", userinfo.path))
    secret = FormField(
        "client_secret", client.client_secret, to=Target(token.origin, "POST", token.path)
    )
    return configured(
        f"auth.social/{provider.name}",
        origins=origins,
        limits=Limits.API,
        credentials=[secret],
        bearer_to=bearer_to,
        network=network(),
    )


def _reject(reason: RejectReason, provider: str, *, detail: str = "") -> SocialLoginFailed:
    return refuse(
        SocialLoginFailed("소셜 로그인에 실패했다", extra={"reason": reason}),
        "auth.login.failed",
        f"social_{reason}",
        meta={"provider": provider} | ({"detail": detail} if detail else {}),
    )


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# ── 시작 ───────────────────────────────────────────────────────────────────────


def start(request: HttpRequest, name: str, intent: Intent = "login", next_url: str = "") -> str:
    """새 state(·PKCE·nonce)를 세션에 두고 제공자 authorize 주소를 돌려준다.
    연결(`link`)은 로그인과 최근 인증이 먼저다. 새 시도는 옛 시도를 지운다."""
    client = client_for(request, name)
    if not (client.client_id and client.client_secret):
        raise _reject("config", name)
    session.discard_expired_pending(request)
    if intent == "link":
        session.require_recent_auth(request)
    caps = client.provider.caps
    attempt = {
        "provider": name,
        "intent": intent,
        "next": safe_next(next_url, ""),
        "state": ids.token_urlsafe(32),
        "verifier": ids.token_urlsafe(64) if caps.pkce else "",
        "nonce": ids.token_urlsafe(32) if caps.nonce else "",
        "started_at": int(now().timestamp()),
    }
    request.session[_ATTEMPT] = attempt
    query = {
        "response_type": "code",
        "client_id": client.client_id,
        "redirect_uri": client.redirect_uri,
        "state": attempt["state"],
    }
    if client.provider.scope:
        query["scope"] = client.provider.scope
    if caps.pkce:
        query["code_challenge"] = code_challenge(str(attempt["verifier"]))
        query["code_challenge_method"] = "S256"
    if caps.nonce:
        query["nonce"] = str(attempt["nonce"])
    return f"{client.provider.authorize_url}?{urllib.parse.urlencode(query)}"


# ── 콜백 ───────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Callback:
    profile: SocialProfile
    intent: Intent
    next_url: str
    # 검증을 통과한 ID 토큰 — 로그인 의도이고 제공자가 돌려줄 주소를 켰을 때만. repr 에 없다.
    id_token: str = field(default="", repr=False)


def finish(request: HttpRequest, name: str, query: Mapping[str, str]) -> Callback:
    """콜백을 끝까지 검사한다. 순서: 시도를 꺼낸다(뒤가 실패해도 사라진다) → 제공자·state(상수
    시간) → 600초 → `error` → `code` → 토큰 교환 → ID 토큰(OIDC) 또는 프로필 API."""
    raw = request.session.pop(_ATTEMPT, None)
    client = client_for(request, name)
    attempt = _mapping(raw)
    state = _str(attempt.get("state"))
    given = query.get("state", "")
    if attempt.get("provider") != name or not state or not hmac.compare_digest(given, state):
        raise _reject("state", name)
    started = attempt.get("started_at")
    if not isinstance(started, int) or now().timestamp() > started + ATTEMPT_MAX_AGE_SECONDS:
        raise _reject("expired", name)
    if query.get("error"):
        raise _reject("denied", name)
    code = query.get("code")
    if not code:
        raise _reject("exchange", name)
    transmitter = transmitter_for(client)
    tokens = _exchange(client, transmitter, code, _str(attempt.get("verifier")), state)
    kept = ""
    if client.provider.caps.oidc:
        profile = _verify_id_token(client, tokens, _str(attempt.get("nonce")))
        kept = tokens["id_token"] if client.provider.post_logout_redirect_uri else ""
    else:
        profile = _fetch_profile(client, transmitter, tokens["access_token"])
    intent: Intent = "link" if attempt.get("intent") == "link" else "login"
    # 연결(`link`)로 받은 토큰은 두지 않는다 — 지금 로그인한 방법의 토큰이 아니다.
    return Callback(profile, intent, _str(attempt.get("next")), kept if intent == "login" else "")


def _exchange(
    client: Client, transmitter: Transmitter, code: str, verifier: str, state: str
) -> dict[str, str]:
    # client_secret 은 전송기가 토큰 요청에만 폼 칸으로 넣는다(FormField).
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": client.redirect_uri,
        "client_id": client.client_id,
    }
    if client.provider.caps.pkce:
        form["code_verifier"] = verifier
    if client.provider.token_state:
        form["state"] = state
    try:
        reply = transmitter.fetch(
            client.provider.token_url,
            method="POST",
            headers={"Accept": "application/json"},
            form=form,
        )
        payload = read_json(reply)
    except (OutboundRefused, OutboundFailed, ValueError) as error:
        raise _reject("exchange", client.provider.name) from error
    access, token_type = payload.get("access_token"), payload.get("token_type")
    if not isinstance(access, str) or not access:
        raise _reject("exchange", client.provider.name)
    if not isinstance(token_type, str) or token_type.lower() != "bearer":
        raise _reject("exchange", client.provider.name)
    tokens = {"access_token": access}
    id_token = payload.get("id_token")
    if isinstance(id_token, str):
        tokens["id_token"] = id_token
    return tokens


def _verify_id_token(client: Client, tokens: Mapping[str, str], nonce: str) -> SocialProfile:
    """OIDC Core 3.1.3.7: 알고리즘·`kid` → JWKS 키로 서명 → `iss` 허용 목록 → `aud` 가 정확히
    `client_id`(목록이면 `azp` 도) → `exp`(30초 여유) → `nonce`(상수 시간)."""
    provider = client.provider
    id_token = tokens.get("id_token")
    if id_token is None:
        raise _reject("token", provider.name)
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as error:
        raise _reject("token", provider.name) from error
    kid = header.get("kid")
    if header.get("alg") != provider.id_token_alg:
        hint = (
            "발급자가 그 알고리즘으로 서명하면 설정 id_token_alg 를 적는다"
            if header.get("alg") in OIDC_ID_TOKEN_ALGS
            else "지원하지 않는 alg 다"
        )
        logger.warning(
            "OIDC 제공자 %r: ID 토큰 헤더 alg=%r 가 검증에 고른 %s 와 다르다 — %s",
            provider.name,
            str(header.get("alg"))[:20],
            provider.id_token_alg,
            hint,
        )
        raise _reject("token", provider.name, detail="alg_mismatch")
    if not isinstance(kid, str):
        raise _reject("token", provider.name)
    key = jwks_cache(provider.jwks_uri, issuer=provider.issuers[0]).key_for(kid)
    if key is None or key.algorithm_name != provider.id_token_alg:
        raise _reject("token", provider.name)
    required = ["iss", "sub", "aud", "exp", "iat"] + (["nonce"] if provider.caps.nonce else [])
    try:
        claims: dict[str, object] = jwt.decode(
            id_token,
            key,
            algorithms=[provider.id_token_alg],
            options={
                "require": required,
                "verify_aud": False,
                "verify_iss": False,
                "verify_exp": False,
                "verify_iat": False,
                "verify_nbf": False,
            },
        )
    except jwt.PyJWTError as error:
        raise _reject("token", provider.name) from error
    aud, exp, sub = claims["aud"], claims["exp"], claims["sub"]
    auds = aud if isinstance(aud, list) else [aud]
    checks = (
        claims["iss"] in provider.issuers,
        client.client_id in auds and (len(auds) == 1 or claims.get("azp") == client.client_id),
        "azp" not in claims or claims["azp"] == client.client_id,
        isinstance(exp, int) and not isinstance(exp, bool),
        isinstance(sub, str) and bool(sub),
    )
    if not all(checks):
        raise _reject("token", provider.name)
    if now().timestamp() > cast(int, exp) + EXP_LEEWAY_SECONDS:
        raise _reject("token", provider.name)
    if provider.caps.nonce and not hmac.compare_digest(_str(claims.get("nonce")), nonce):
        raise _reject("token", provider.name)
    return SocialProfile(
        provider.name,
        cast(str, sub),
        _str(claims.get("email")),
        claims.get("email_verified") is True,
        _str(claims.get("name")),
        cast(str, claims["iss"]) if provider.pin_issuer else "",
    )


def _fetch_profile(client: Client, transmitter: Transmitter, access_token: str) -> SocialProfile:
    provider = client.provider
    assert provider.parse_profile is not None
    try:
        reply = transmitter.fetch(
            provider.userinfo_url, headers={"Accept": "application/json"}, bearer=access_token
        )
        return provider.parse_profile(read_json(reply))
    except (OutboundRefused, OutboundFailed, ValueError) as error:
        raise _reject("profile", provider.name) from error


# ── 로그인·연결·해제 ───────────────────────────────────────────────────────────


def _first_login_hook() -> Callable[[SocialProfile], AbstractBaseUser | None] | None:
    path = auth_settings().on_first_social_login
    if not path:
        return None
    return cast(Callable[[SocialProfile], "AbstractBaseUser | None"], import_string(str(path)))


def _allow_hook() -> Callable[[SocialProfile], bool] | None:
    path = auth_settings().allow_social_login
    if not path:
        return None
    return cast(Callable[[SocialProfile], bool], import_string(str(path)))


def _gate(profile: SocialProfile, action: str = "auth.login.failed") -> None:
    """`ALLOW_SOCIAL_LOGIN(profile) -> bool` — 로그인과 연결(link)마다 부른다. `True` 만 들이고
    (예외·그 밖의 값은 거부) 거부하면 세션·연결을 만들기 전에 보안 기록(`not_allowed`)을 남긴다.
    `action` 은 로그인 `auth.login.failed`, 연결 `auth.identity.link_refused`. 기록에는 제공자·
    발급자·`sub` 만 — 토큰·코드는 이 줄까지 오지 않는다."""
    hook = _allow_hook()
    if hook is None:
        return
    try:
        allowed = hook(profile) is True
    except (
        Exception
    ) as error:  # 앱 훅이 터지면 닫는다 — 로그에는 예외 클래스 이름만(메시지·값 없음)
        logger.warning("ALLOW_SOCIAL_LOGIN 훅이 예외로 끝나 거부했다: %s", type(error).__name__)
        allowed = False
    if not allowed:
        raise refuse(
            IdentityNotLinked("이 외부 신원은 허용되지 않았다"),
            action,
            "not_allowed",
            meta={"provider": profile.provider, "issuer": profile.issuer}
            | session.audit_identifier("sub", profile.sub),
        )


def sign_in(request: HttpRequest, profile: SocialProfile, id_token: str = "") -> session.LoginStep:
    """연결된 사용자로 로그인한다(TOTP 가 켜졌으면 그 단계로). 먼저 `ALLOW_SOCIAL_LOGIN` 이 들인
    신원만 본다. 연결이 없으면 가입 정책 `ON_FIRST_SOCIAL_LOGIN(profile) -> user | None` 에 묻는다
    — 기본은 거부. 같은 이메일의 사용자가 있어도 자동으로 합치지 않는다(사유 `same_email`)."""
    _gate(profile)
    identity = (
        ExternalIdentity.objects.select_related("user")
        .filter(provider=profile.provider, provider_sub=profile.sub)
        .first()
    )
    if identity is None:
        hook = _first_login_hook()
        user = hook(profile) if hook is not None else None
        if user is None:
            raise refuse(
                IdentityNotLinked("연결된 계정이 없다"),
                "auth.login.failed",
                "same_email" if _email_taken(profile) else "not_linked",
                meta={"provider": profile.provider},
            )
        identity = _create(user, profile)
    elif identity.issuer != profile.issuer:
        raise _issuer_changed(
            identity, profile, IdentityNotLinked("연결된 계정이 없다"), "auth.login.failed"
        )
    user = identity.user
    if not user.is_active:
        raise refuse(
            IdentityNotLinked("연결된 계정이 없다"),
            "auth.login.failed",
            "inactive",
            meta={"provider": profile.provider},
        )
    return session.begin_login(
        request, user, method=f"{end_session.SOCIAL_PREFIX}{profile.provider}", id_token=id_token
    )


def _issuer_changed[E: KitError](
    identity: ExternalIdentity, profile: SocialProfile, error: E, action: str
) -> E:
    """연결된 발급자와 지금 설정 발급자가 다르다 — 같은 이름·`sub` 라도 다른 사람일 수 있어 자동으로
    다시 묶지 않고 거부한다(연결 행은 그대로). 감사 `meta` 의 발급자는 설정 값이라 원문이다."""
    meta = {
        "provider": profile.provider,
        "issuer": profile.issuer,
        "linked_issuer": identity.issuer,
    }
    return refuse(
        error, action, "issuer_changed", meta=meta | session.audit_identifier("sub", profile.sub)
    )


def _email_taken(profile: SocialProfile) -> bool:
    from django.contrib.auth import get_user_model

    if not profile.email:
        return False
    return get_user_model()._default_manager.filter(email__iexact=profile.email).exists()


def _create(user: AbstractBaseUser, profile: SocialProfile) -> ExternalIdentity:
    try:
        with transaction.atomic():
            identity = ExternalIdentity.objects.create(
                user=user,
                provider=profile.provider,
                provider_sub=profile.sub,
                issuer=profile.issuer,
                email=profile.email,
                email_verified=profile.email_verified,
                display_name=profile.display_name,
                linked_at=now(),
            )
    except IntegrityError as error:
        raise IdentityInUse("이 외부 신원은 이미 다른 계정에 연결돼 있다") from error
    record_change(
        "auth.identity.linked",
        target_type="user",
        target_id=user.pk,
        changes={},
        meta={"provider": profile.provider},
        tenant_id=None,
    )
    return identity


def link(request: HttpRequest, profile: SocialProfile) -> ExternalIdentity:
    """지금 사용자에 외부 신원을 잇는다(최근 인증). 먼저 `ALLOW_SOCIAL_LOGIN` 이 들인 신원만 본다.
    이미 다른 사용자 것이면 `identity_in_use`."""
    user = session.signed_in_user(request)
    session.require_recent_auth(request)
    _gate(profile, "auth.identity.link_refused")
    existing = ExternalIdentity.objects.filter(
        provider=profile.provider, provider_sub=profile.sub
    ).first()
    if existing is not None:
        if existing.issuer != profile.issuer:
            raise _issuer_changed(
                existing,
                profile,
                IdentityInUse("이 외부 신원은 다른 발급자의 것으로 연결돼 있다"),
                "auth.identity.link_refused",
            )
        if existing.user_id != user.pk:
            raise refuse(
                IdentityInUse("이 외부 신원은 이미 다른 계정에 연결돼 있다"),
                "auth.identity.link_refused",
                "in_use",
                meta={"provider": profile.provider},
            )
        return existing
    return _create(user, profile)


def unlink(request: HttpRequest, identity_id: int) -> None:
    """외부 신원을 끊는다(최근 인증). 비밀번호가 없는 사용자의 마지막 신원은 `last_identity`."""
    user = session.signed_in_user(request)
    session.require_recent_auth(request)
    with transaction.atomic():
        identities = list(
            ExternalIdentity.objects.select_for_update().filter(user_id=user.pk).order_by("pk")
        )
        target = next((i for i in identities if i.pk == identity_id), None)
        if target is None:
            raise NotFound("외부 신원이 없다")
        if len(identities) == 1 and not user.has_usable_password():
            raise LastIdentity("마지막 로그인 수단은 끊지 못한다")
        target.delete()
    record_change(
        "auth.identity.unlinked",
        target_type="user",
        target_id=user.pk,
        changes={},
        meta={"provider": target.provider},
        tenant_id=None,
    )
