"""인가 서버 엔드포인트(spec/modules/auth.md 「인가 서버」) — authlib 1.9 위에.

authlib 이 맡는 것: 요청 해석, 클라이언트 인증(basic·post·none), `redirect_uri` 정확 비교,
PKCE 검증, OAuth 오류 응답, OIDC ID 토큰 서명(`at_hash`·`nonce`·`auth_time`).
키트가 더하는 것: PKCE S256 필수, RFC 8707 `resource` 결속(`invalid_target`), 등록 스코프만,
테넌트·동의, grant 판(`gv`) 잠금, 리프레시 회전·재사용 감지, CIMD 클라이언트, 비밀 해시 저장.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, ClassVar, Concatenate, cast

from authlib.integrations.django_oauth2 import AuthorizationServer as DjangoServer
from authlib.oauth2 import OAuth2Error
from authlib.oauth2.rfc6749 import ClientMixin, grants
from authlib.oauth2.rfc6749.errors import (
    InvalidGrantError,
    InvalidRequestError,
    InvalidScopeError,
)
from authlib.oauth2.rfc7009 import RevocationEndpoint
from authlib.oauth2.rfc7636 import CodeChallenge
from authlib.oidc.core.grants import OpenIDCode
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import URLPattern, path
from django.utils.module_loading import import_string
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from joserfc.jwk import OKPKey, RSAKey

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.auth import cimd, issuer, keys
from sandcorp_kit.auth.conf import auth_settings
from sandcorp_kit.auth.crypto import hash_secret
from sandcorp_kit.auth.middleware import bearer_token
from sandcorp_kit.auth.models import AuthorizationCode, Consent, OAuthClient
from sandcorp_kit.auth.tokens import TokenRejected, scope_names, validate_access_token
from sandcorp_kit.core import state
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import NoTenantContext, NotFound, Unauthenticated
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.scopes import normalize
from sandcorp_kit.core.state import FamilyInfo

if TYPE_CHECKING:
    from authlib.oauth2.rfc6749 import OAuth2Request
    from django.contrib.auth.models import User as AbstractBaseUser

AUTH_METHODS = ["client_secret_basic", "client_secret_post", "none"]
OPENID = "openid"


class InvalidTargetError(OAuth2Error):
    """RFC 8707 — `resource` 가 등록 안 됐거나 인가 때와 다르다(authorize 는 없어도 거절)."""

    error = "invalid_target"


class TenantRequired(NoTenantContext):
    """authorize 에서 테넌트를 고를 수 없다 — `NoTenantContext` 의 code·상태 그대로(C9)."""


# ── 클라이언트 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class KitClient(ClientMixin):
    row: OAuthClient

    def get_client_id(self) -> str:
        return self.row.client_id

    def get_default_redirect_uri(self) -> None:
        return None  # `redirect_uri` 는 늘 요청에 있어야 한다(OAuth 2.1)

    def get_allowed_scope(self, scope: str | None) -> str:
        allowed = {*self.row.allowed_scopes, OPENID}
        return " ".join(s for s in (scope or "").split() if s in allowed)

    def check_redirect_uri(self, redirect_uri: str) -> bool:
        return redirect_uri in self.row.redirect_uris

    def check_client_secret(self, client_secret: str) -> bool:
        return bool(self.row.secret_hash) and check_password(client_secret, self.row.secret_hash)

    def check_endpoint_auth_method(self, method: str, endpoint: str) -> bool:
        if self.row.type == OAuthClient.Type.PUBLIC:
            return method == "none"
        return method in ("client_secret_basic", "client_secret_post")

    def check_response_type(self, response_type: str) -> bool:
        return response_type == "code"

    def check_grant_type(self, grant_type: str) -> bool:
        return grant_type in ("authorization_code", "refresh_token")


def find_client(client_id: str) -> OAuthClient | None:
    row = OAuthClient.objects.filter(client_id=client_id, active=True).first()
    if cimd.is_metadata_url(client_id) and (row is None or row.metadata_url):
        return cimd.client_from_metadata(client_id)
    return row


def _scopes_ok(client: OAuthClient, scope: str) -> bool:
    requested = scope.split()
    allowed = {*client.allowed_scopes, OPENID}
    return bool(requested) and all(s in allowed for s in requested)


def _record_narrowed(client: OAuthClient, tenant: Tenant, asked: str, granted: str) -> None:
    """청한 것보다 줄여 발급했으면 남긴다. 청한 값은 요청이 정하므로 길이를 자른다."""
    requested = list(dict.fromkeys(asked.split()))
    given = list(dict.fromkeys(granted.split()))
    if set(requested) <= set(given):
        return
    record_change(
        "auth.scope.narrowed",
        target_type="kit_auth.client",
        target_id=client.pk,
        changes={"scopes": ([name[:100] for name in requested[:50]], [*given])},
        meta={"client_id": client.client_id},
        tenant_id=tenant.pk,
    )


def _resource_param(request: OAuth2Request) -> str | None:
    values = request.payload.datalist.get("resource", [])
    return values[0] if len(values) == 1 else None


def _check_token_resource(request: OAuth2Request, bound: str) -> None:
    """`/token` 의 `resource`(RFC 8707 은 선택): 없으면 grant 에 묶인 자원을 쓰고, 있으면 그 자원과
    정확히 하나로 같아야 한다 — 다른 값·여러 값은 `invalid_target`."""
    if not request.payload.datalist.get("resource"):
        return
    if _resource_param(request) != bound:
        raise InvalidTargetError("resource does not match the authorization request")


# ── 인가 코드 ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Code:
    row: AuthorizationCode

    @property
    def code_challenge(self) -> str:
        return self.row.code_challenge

    @property
    def code_challenge_method(self) -> str:
        return "S256"

    def get_redirect_uri(self) -> str:
        return self.row.redirect_uri

    def get_scope(self) -> str:
        return self.row.scope

    def get_nonce(self) -> str | None:
        return self.row.nonce or None

    def get_auth_time(self) -> int:
        return self.row.auth_time

    def get_acr(self) -> None:
        return None

    def get_amr(self) -> None:
        return None


class _CodeGrant(grants.AuthorizationCodeGrant):
    TOKEN_ENDPOINT_AUTH_METHODS: ClassVar[list[str]] = AUTH_METHODS
    # 인가 뷰가 채운다.
    kit_tenant: Tenant
    kit_auth_time: int

    def validate_authorization_request(self) -> str:
        redirect_uri = cast(str, super().validate_authorization_request())
        payload = self.request.payload
        where = {"state": payload.state, "redirect_uri": redirect_uri}
        data = payload.data
        if data.get("code_challenge_method") != "S256" or not data.get("code_challenge"):
            raise InvalidRequestError("PKCE S256 code_challenge is required", **where)
        if _resource_param(self.request) not in issuer.resources():
            raise InvalidTargetError("exactly one registered resource is required", **where)
        client = cast(KitClient, self.request.client).row
        # authlib 이 `request.scope` 에 청한 것과 허용 목록의 교집합을 넣었다. CIMD 클라이언트는
        # 자원 메타데이터가 알린 목록(클라이언트와 무관)을 청하므로 겹치는 것만 낸다(RFC 6749
        # 3.3). 등록한 클라이언트는 허용 밖이 하나라도 있으면 통째로 거부한다.
        scope = self.request.scope if client.metadata_url else payload.scope or ""
        if not _scopes_ok(client, scope):
            raise InvalidScopeError(**where)
        return redirect_uri

    def save_authorization_code(self, code: str, request: OAuth2Request) -> None:
        client = cast(KitClient, request.client).row
        user = cast("AbstractBaseUser", request.user)
        data = request.payload.data
        AuthorizationCode.objects.create(
            code_hash=hash_secret("code:" + code),
            client=client,
            user=user,
            tenant=self.kit_tenant,
            redirect_uri=request.payload.redirect_uri,
            scope=request.scope,
            resource=cast(str, _resource_param(request)),
            nonce=data.get("nonce", "")[:255],
            code_challenge=data["code_challenge"],
            auth_time=self.kit_auth_time,
            grant_version=issuer.current_grant_version(user.pk, client, self.kit_tenant),
            expires_at=now() + timedelta(seconds=issuer.CODE_TTL),
        )
        _record_narrowed(client, self.kit_tenant, request.payload.scope, request.scope)

    def query_authorization_code(self, code: str, client: KitClient) -> _Code | None:
        row = (
            AuthorizationCode.objects.select_for_update()
            .select_related("user", "tenant", "client")
            .filter(code_hash=hash_secret("code:" + code), client=client.row)
            .first()
        )
        if row is None:
            return None
        if row.used_at is not None:
            # 코드 재사용: 그 코드로 받은 토큰까지 끊는다(RFC 6749 4.1.2).
            issuer.revoke_grants(
                reason="code_reuse", user_id=row.user_id, client=row.client, tenant_id=row.tenant_id
            )
            from sandcorp_kit.audit.security import record_security

            record_security(
                "auth.token.reuse_detected", "code_reuse", meta={"client_id": row.client.client_id}
            )
            return None
        if row.expires_at <= now():
            return None
        return _Code(row)

    def validate_token_request(self) -> None:
        super().validate_token_request()
        code = cast(_Code, self.request.authorization_code).row
        _check_token_resource(self.request, code.resource)
        version = issuer.lock_grant_version(code.user_id, code.client, code.tenant)
        if version != code.grant_version:
            raise InvalidGrantError("grant was revoked")
        self.request.kit_grant_version = version

    def delete_authorization_code(self, authorization_code: _Code) -> None:
        row = authorization_code.row
        row.used_at = now()
        row.save(update_fields=["used_at"])

    def authenticate_user(self, authorization_code: _Code) -> AbstractBaseUser | None:
        user = authorization_code.row.user
        return user if user.is_active else None

    def generate_token(
        self,
        user: AbstractBaseUser | None = None,
        scope: str | None = None,
        grant_type: str | None = None,
        expires_in: int | None = None,
        include_refresh_token: bool = True,
    ) -> dict[str, object]:
        code = cast(_Code, self.request.authorization_code).row
        refresh_token = issuer.start_refresh_family(
            user_pk=code.user_id,
            client=code.client,
            tenant=code.tenant,
            scope=code.scope,
            resource=code.resource,
            auth_time=code.auth_time,
        )
        return _token_response(
            code.user,
            code.client,
            code.tenant,
            code.scope,
            code.resource,
            refresh_token,
            self.request,
        )


def _token_response(
    user: AbstractBaseUser,
    client: OAuthClient,
    tenant: Tenant,
    scope: str,
    resource: str,
    refresh_token: str,
    request: OAuth2Request,
) -> dict[str, object]:
    access = issuer.mint_access_token(
        user=user,
        client=client,
        tenant=tenant,
        scope=scope,
        resource=resource,
        grant_version=cast(int, request.kit_grant_version),
    )
    return {
        "token_type": "Bearer",
        "access_token": access,
        "expires_in": issuer.ACCESS_TTL,
        "scope": scope,
        "refresh_token": refresh_token,
    }


type ExtraClaims = Callable[[AbstractBaseUser, OAuthClient], Mapping[str, object]]
_RESERVED_CLAIMS = (
    "iss",
    "sub",
    "aud",
    "exp",
    "iat",
    "nbf",
    "nonce",
    "at_hash",
    "auth_time",
    "azp",
)
_id_token_client: ContextVar[OAuthClient] = ContextVar("kit_id_token_client")


class _OpenID(OpenIDCode):
    def exists_nonce(self, nonce: str, request: OAuth2Request) -> bool:
        return False

    def generate_user_info(self, user: AbstractBaseUser, scope: str) -> dict[str, object]:
        claims: dict[str, object] = {}
        hook = auth_settings().extra_claims
        if hook:  # 확장 지점 `extra_claims(user, client) -> dict` — 예약 클레임은 덮지 못한다
            client = _id_token_client.get()
            claims.update(cast(ExtraClaims, import_string(str(hook)))(user, client))
        for reserved in _RESERVED_CLAIMS:
            claims.pop(reserved, None)
        claims["sub"] = str(user.pk)
        return claims

    def encode_id_token(self, token: dict[str, object], request: OAuth2Request) -> str:
        reset = _id_token_client.set(cast(KitClient, request.client).row)
        try:
            return cast(str, super().encode_id_token(token, request))
        finally:
            _id_token_client.reset(reset)

    def get_client_algorithm(self, client: KitClient) -> str:
        return client.row.id_token_signed_response_alg

    def resolve_client_private_key(self, client: KitClient) -> object:
        alg = cast(keys.Alg, self.get_client_algorithm(client))
        pem = keys.private_pem(keys.active_key(alg))
        return RSAKey.import_key(pem) if alg == "RS256" else OKPKey.import_key(pem)

    def get_encode_header(self, client: KitClient) -> dict[str, str]:
        alg = cast(keys.Alg, self.get_client_algorithm(client))
        return {"alg": alg, "kid": keys.active_key(alg).kid, "typ": "JWT"}

    def get_client_claims(self, client: KitClient) -> dict[str, object]:
        issued = int(now().timestamp())
        return {
            "iss": issuer.issuer_url(),
            "aud": client.row.client_id,
            "iat": issued,
            "exp": issued + issuer.ACCESS_TTL,
        }


# ── 리프레시 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Refresh:
    family: FamilyInfo
    # 이 요청이 낸 토큰 문자열과, 회전 직후 유예 안에 다시 온 옛 토큰인지(`REFRESH_REUSE_GRACE`).
    value: str = ""
    replay: bool = False

    def check_client(self, client: KitClient) -> bool:
        return self.family.client_pk == str(client.row.pk)

    def get_scope(self) -> str:
        return self.family.scope


@dataclass(frozen=True, slots=True)
class _Parties:
    user: AbstractBaseUser
    client: OAuthClient
    tenant: Tenant


def _parties(family: FamilyInfo) -> _Parties | None:
    """패밀리가 가리키는 사용자·클라이언트·테넌트. 하나라도 없으면 None(백엔드가 db 가 아니면
    행이 지워진 뒤에도 패밀리가 남을 수 있다)."""
    user = get_user_model().objects.filter(pk=family.user_pk).first()
    client = OAuthClient.objects.filter(pk=family.client_pk).first()
    tenant = Tenant.objects.filter(pk=family.tenant_pk).first()
    if user is None or client is None or tenant is None:
        return None
    return _Parties(user, client, tenant)


class _RefreshGrant(grants.RefreshTokenGrant):
    TOKEN_ENDPOINT_AUTH_METHODS: ClassVar[list[str]] = AUTH_METHODS
    INCLUDE_NEW_REFRESH_TOKEN = True
    kit_parties: _Parties
    kit_scope: str  # 이번 액세스 토큰의 스코프
    kit_kept: str  # 패밀리에 남길 스코프

    def authenticate_refresh_token(self, refresh_token: str) -> _Refresh | None:
        found = issuer.find_refresh_token(refresh_token, cast(KitClient, self.request.client).row)
        return None if found is None else _Refresh(found[0], refresh_token, found[1])

    def validate_token_request(self) -> None:
        super().validate_token_request()
        family = cast(_Refresh, self.request.refresh_token).family
        _check_token_resource(self.request, family.resource)
        parties = _parties(family)
        if parties is None or not parties.client.active:
            raise InvalidGrantError()
        self.kit_parties = parties
        # 지금 허용 목록으로 다시 거른다(#221) — 설정·`allowed_scopes` 를 줄인 뒤의 갱신이 옛 넓은
        # 스코프를 다시 찍지 않는다. 남는 것이 없으면 이 grant 로는 낼 것이 없다(회전보다 앞).
        allowed = KitClient(parties.client)
        self.kit_kept = allowed.get_allowed_scope(family.scope)
        self.kit_scope = allowed.get_allowed_scope(self.request.payload.scope or family.scope)
        if not self.kit_scope:
            raise InvalidGrantError()
        self.request.kit_grant_version = issuer.lock_grant_version(
            parties.user.pk, parties.client, parties.tenant
        )

    def authenticate_user(self, refresh_token: _Refresh) -> AbstractBaseUser | None:
        user = self.kit_parties.user
        return user if user.is_active else None

    def revoke_old_credential(self, refresh_token: _Refresh) -> None:
        return None  # 옛 토큰을 쓴 것으로 표시하는 일은 `generate_token` 의 회전 한 번이 한다

    def generate_token(
        self,
        user: AbstractBaseUser | None = None,
        scope: str | None = None,
        grant_type: str | None = None,
        expires_in: int | None = None,
        include_refresh_token: bool = True,
    ) -> dict[str, object]:
        presented = cast(_Refresh, self.request.refresh_token)
        rotated = issuer.rotate_refresh_token(presented.value, self.kit_parties.client)
        if (
            rotated is None
        ):  # 확인과 회전 사이에 다른 요청이 먼저 썼다(재사용이면 패밀리는 폐기됐다)
            raise InvalidGrantError()
        parties = self.kit_parties
        held = presented.family.scope
        if self.kit_kept != held:  # 줄인 것을 패밀리에 남겨 다음 갱신이 다시 넓어지지 않는다
            state.refresh_store().narrow_family(presented.family.id, self.kit_kept)
            _record_narrowed(parties.client, parties.tenant, held, self.kit_kept)
        return _token_response(
            parties.user,
            parties.client,
            parties.tenant,
            self.kit_scope,
            presented.family.resource,
            rotated[1],
            self.request,
        )


# ── 회수(RFC 7009) ────────────────────────────────────────────────────────


class _Revocation(RevocationEndpoint):
    CLIENT_AUTH_METHODS: ClassVar[list[str]] = AUTH_METHODS

    def query_token(self, token_string: str, token_type_hint: str | None) -> _Refresh | None:
        family = state.refresh_store().lookup(issuer.refresh_hash(token_string))
        return None if family is None else _Refresh(family)

    def revoke_token(self, token: _Refresh, request: OAuth2Request) -> None:
        state.refresh_store().revoke_family(token.family.id, reason="revoked", at=now())


# ── 서버 ──────────────────────────────────────────────────────────────────


class KitAuthorizationServer(DjangoServer):
    def __init__(self) -> None:
        super().__init__(OAuthClient, None)
        self.register_grant(
            _CodeGrant, [CodeChallenge(required=True), _OpenID(require_nonce=False)]
        )
        self.register_grant(_RefreshGrant)
        self.register_endpoint(_Revocation)

    def query_client(self, client_id: str) -> KitClient | None:
        row = find_client(client_id)
        return None if row is None else KitClient(row)

    def save_token(self, token: dict[str, object], request: OAuth2Request) -> None:
        return None  # 리프레시 토큰은 발급 때 해시로 저장했다. 액세스 토큰은 저장하지 않는다.

    def validate_requested_scope(self, scope: str) -> None:
        return None  # 클라이언트별 허용 목록은 grant 가 본다


server = KitAuthorizationServer()
CodeChallenge.SUPPORTED_CODE_CHALLENGE_METHOD = ["S256"]


# ── 뷰 ────────────────────────────────────────────────────────────────────


def _tenant_for(user: AbstractBaseUser) -> Tenant:
    tenant = current_tenant_or_none()
    if tenant is not None:
        return tenant  # TenantMiddleware 가 멤버십을 이미 확인했다
    if tenancy() == "multi":
        memberships = list(
            Membership.objects.filter(user_id=user.pk, status=Membership.Status.ACTIVE)
            .select_related("tenant")
            .filter(tenant__status=Tenant.Status.ACTIVE)[:2]
        )
        if len(memberships) == 1:
            return memberships[0].tenant
    raise TenantRequired("테넌트를 골라야 한다(서브도메인이나 X-Tenant)")


def _consented(user: AbstractBaseUser, client: OAuthClient, tenant: Tenant, scope: str) -> bool:
    if client.first_party:
        return True
    consent = Consent.objects.filter(
        user_id=user.pk, client=client, tenant=tenant, revoked_at__isnull=True
    ).first()
    return consent is not None and set(scope.split()) <= set(consent.scopes)


def grant_consent(user: AbstractBaseUser, client: OAuthClient, tenant: Tenant, scope: str) -> None:
    consent, _created = Consent.objects.get_or_create(
        user_id=user.pk,
        client=client,
        tenant=tenant,
        defaults={"scopes": [], "granted_at": now()},
    )
    before = [] if consent.revoked_at is not None else list(consent.scopes)
    consent.scopes = sorted(normalize({*before, *scope.split()} - {OPENID}) | {OPENID})
    consent.granted_at = now()
    consent.revoked_at = None
    consent.save()
    record_change(
        "auth.consent.granted",
        target_type="kit_auth.consent",
        target_id=consent.pk,
        changes={"scopes": (before, list(consent.scopes))},
        meta={"client_id": client.client_id},
        tenant_id=tenant.pk,
    )


def revoke_consent(consent: Consent) -> None:
    """동의 철회 — 그 (사용자, 클라이언트, 테넌트)의 토큰이 다음 요청부터 거부된다."""
    with transaction.atomic():
        before = list(consent.scopes)
        consent.revoked_at = now()
        consent.save(update_fields=["revoked_at"])
        issuer.revoke_grants(
            reason="consent",
            user_id=consent.user_id,
            client=consent.client,
            tenant_id=consent.tenant_id,
        )
        record_change(
            "auth.consent.revoked",
            target_type="kit_auth.consent",
            target_id=consent.pk,
            changes={"scopes": (before, [])},
            meta={"client_id": consent.client.client_id},
            tenant_id=consent.tenant_id,
        )


def _auth_time(request: HttpRequest) -> int:
    from sandcorp_kit.auth.session import AUTH_AT

    value = request.session.get(AUTH_AT)
    return int(value) if isinstance(value, int | float) else int(now().timestamp())


@require_http_methods(["GET", "POST"])
def authorize(request: HttpRequest) -> HttpResponse:
    user = request.user
    if not user.is_authenticated:
        login_url = str(auth_settings().login_url) or None
        return redirect_to_login(request.get_full_path(), login_url)
    tenant = _tenant_for(user)
    try:
        grant = server.get_consent_grant(request, end_user=user)
    except OAuth2Error as error:
        return cast(HttpResponse, server.handle_error_response(request, error))
    oauth = grant.request
    client = cast(KitClient, oauth.client).row
    scope = oauth.scope  # CIMD 는 줄인 목록 — 동의 화면·기억하는 동의도 이것이다
    if not _consented(user, client, tenant, scope):
        decision = request.POST.get("decision") if request.method == "POST" else None
        if decision is None:
            template = str(auth_settings().consent_template)
            context = {"client": client, "scopes": scope.split(), "tenant": tenant}
            return render(request, template, context)
        if decision != "allow":
            return cast(HttpResponse, server.create_authorization_response(request, None, grant))
        grant_consent(user, client, tenant, scope)
    grant.kit_tenant = tenant
    grant.kit_auth_time = _auth_time(request)
    with transaction.atomic():
        return cast(HttpResponse, server.create_authorization_response(request, user, grant))


@csrf_exempt
@require_POST
def token(request: HttpRequest) -> HttpResponse:
    with issuer.rotation_guard() as guard:
        with transaction.atomic():
            response = cast(HttpResponse, server.create_token_response(request))
            if response.status_code >= 400 and guard.rotations:
                # 회전한 뒤 오류 응답으로 끝났다 — 낸 토큰이 없다. db 는 회전이 이 트랜잭션
                # 안이라 롤백이 되돌린다(다른 효과는 별도 연결로 쓴 보안 기록뿐이라 남는다).
                transaction.set_rollback(True)
        if response.status_code >= 400:  # redis·memory 는 트랜잭션 밖이라 직접 되돌린다
            guard.undo()
    response["Cache-Control"] = "no-store"
    return response


@csrf_exempt
@require_POST
def revoke(request: HttpRequest) -> HttpResponse:
    with transaction.atomic():
        return cast(HttpResponse, server.create_endpoint_response("revocation", request))


@csrf_exempt
@require_http_methods(["GET", "POST"])
def userinfo(request: HttpRequest) -> JsonResponse:
    """OIDC UserInfo. 키트가 발급한 `openid` 토큰만(자원 하나에 결속돼 있으니 그 `aud` 로 검증)."""
    value = bearer_token(request)
    if value is None:
        raise Unauthenticated("토큰이 없다")
    from sandcorp_kit.auth.resource import reject

    try:
        import jwt

        aud = jwt.decode(value, options={"verify_signature": False}).get("aud")
        if not isinstance(aud, str) or aud not in issuer.resources():
            raise TokenRejected("audience")
        access = validate_access_token(value, audience=aud)
    except (jwt.PyJWTError, TokenRejected) as error:
        raise reject(getattr(error, "reason", "malformed")) from error
    if not access.issuer.local or OPENID not in access.scopes:
        raise reject("scope")
    return JsonResponse({"sub": access.sub})


@require_GET
def jwks(request: HttpRequest) -> JsonResponse:
    return JsonResponse(keys.jwks())


def metadata() -> dict[str, object]:
    base = issuer.issuer_url()
    scopes = sorted({OPENID, *scope_names(auth_settings().scopes)})
    return {
        "issuer": base,
        "authorization_endpoint": base + "/oauth/authorize",
        "token_endpoint": base + "/oauth/token",
        "revocation_endpoint": base + "/oauth/revoke",
        "userinfo_endpoint": base + "/oauth/userinfo",
        "jwks_uri": base + issuer.JWKS_PATH,
        "scopes_supported": scopes,
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": AUTH_METHODS,
        "revocation_endpoint_auth_methods_supported": AUTH_METHODS,
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256", "EdDSA"],
        "client_id_metadata_document_supported": cimd.enabled(),
    }


@require_GET
def server_metadata(request: HttpRequest) -> JsonResponse:
    return JsonResponse(metadata())


@require_GET
def consents(request: HttpRequest) -> JsonResponse:
    if not request.user.is_authenticated:
        raise Unauthenticated("로그인이 필요하다")
    rows = Consent.objects.filter(user_id=request.user.pk, revoked_at__isnull=True).select_related(
        "client", "tenant"
    )
    items = [
        {
            "id": row.pk,
            "client_id": row.client.client_id,
            "client_name": row.client.name,
            "tenant": row.tenant.slug,
            "scopes": row.scopes,
            "granted_at": row.granted_at.isoformat(),
        }
        for row in rows.order_by("pk")
    ]
    return JsonResponse({"items": items})


@require_POST
def consent_revoke(request: HttpRequest, consent_id: int) -> HttpResponse:
    if not request.user.is_authenticated:
        raise Unauthenticated("로그인이 필요하다")
    row = (
        Consent.objects.select_related("client")
        .filter(pk=consent_id, user_id=request.user.pk, revoked_at__isnull=True)
        .first()
    )
    if row is None:
        raise NotFound("동의가 없다")
    revoke_consent(row)
    return HttpResponse(status=204)


def _server_mode[**P](
    view: Callable[Concatenate[HttpRequest, P], HttpResponse],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """`MODES` 에 `authorization_server` 가 없으면 인가 서버 끝점은 없는 것과 같다(404)."""

    @functools.wraps(view)
    def gated(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if not issuer.enabled():
            raise NotFound("인가 서버가 꺼져 있다")
        return view(request, *args, **kwargs)

    return gated


def oauth_urls() -> list[URLPattern]:
    """`path("", include(oauth_urls()))` — 사이트 뿌리에 둔다. `authorization_server` 모드에서만."""
    routes: list[tuple[str, Callable[..., HttpResponse], str]] = [
        ("oauth/authorize", authorize, "kit-oauth-authorize"),
        ("oauth/token", token, "kit-oauth-token"),
        ("oauth/revoke", revoke, "kit-oauth-revoke"),
        ("oauth/userinfo", userinfo, "kit-oauth-userinfo"),
        ("oauth/jwks.json", jwks, "kit-oauth-jwks"),
        ("oauth/consents", consents, "kit-oauth-consents"),
        ("oauth/consents/<int:consent_id>/revoke", consent_revoke, "kit-oauth-revoke-consent"),
        (".well-known/openid-configuration", server_metadata, "kit-oidc-configuration"),
        (".well-known/oauth-authorization-server", server_metadata, "kit-oauth-metadata"),
    ]
    return [path(route, _server_mode(view), name=name) for route, view, name in routes]
