"""자원 서버 모드(spec/modules/auth.md 「자원 서버」) — authkit `resource`·`django` 이식.

`BearerMiddleware` 를 `AuthenticationMiddleware` 뒤, `TenantMiddleware` **앞**에 둔다.

- `Authorization: Bearer` 가 오면 `validate_access_token` → 실패는 401 `invalid_token`
  (`WWW-Authenticate: Bearer error="invalid_token", resource_metadata="…"`, 보안 기록).
- 사람 토큰: `FederatedSubject(iss, sub)` → 사용자(없으면 `ON_FIRST_FEDERATED_LOGIN`, 기본 거부).
  실효 스코프 = 토큰 스코프 ∩ 그 사용자의 문맥 테넌트 역할 스코프.
- 클라이언트 토큰(`AccessToken.is_client` — `sub` = `client:<client_id>` 또는 `client_id`):
  `FederatedClient(iss, client_id)` → 그 테넌트의 `ClientRoleAssignment` 역할 스코프 ∩ 토큰 스코프.
  배정이 없으면 빈 집합.
- 토큰의 테넌트 클레임(issuer 설정 `tenant_claim`)은 테넌트 후보다(헤더와 다르면 `tenant_mismatch`).
- 외부 발급자의 사람 토큰은 `ALLOW_FEDERATED_USER` 가 있으면 요청마다 묻는다(거부 403).
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Literal, cast, get_args

from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import URLPattern, path
from django.utils.module_loading import import_string
from django.views.decorators.http import require_GET

from sandcorp_kit.audit.security import refuse
from sandcorp_kit.auth import session
from sandcorp_kit.auth.conf import auth_settings, bearer_applies
from sandcorp_kit.auth.middleware import bearer_token
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient, FederatedSubject
from sandcorp_kit.auth.tokens import (
    AccessToken,
    TokenRejected,
    TrustedIssuer,
    is_scope_token,
    scope_names,
    trusted_issuers,
    validate_access_token,
)
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import KitError, NotFound, NotPermitted, TenantForbidden
from sandcorp_kit.core.middleware import answer
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import intersect, normalize
from sandcorp_kit.core.tenancy import TOKEN_CLAIM, TOKEN_CLAIMS_ATTR, TOKEN_PRINCIPAL_ATTR
from sandcorp_kit.perm.effective import delegated_scopes

if TYPE_CHECKING:
    from django.contrib.auth.models import User as AbstractBaseUser

log = logging.getLogger("sandcorp_kit.auth")

ACCESS_TOKEN_ATTR = "kit_access_token"
WELL_KNOWN = "/.well-known/oauth-protected-resource"


def metadata_url(resource: str) -> str:
    """RFC 9728 3.1: 호스트와 경로 사이에 well-known 을 끼운다."""
    parts = urllib.parse.urlsplit(resource)
    tail = "" if parts.path in ("", "/") else parts.path
    return f"{parts.scheme}://{parts.netloc}{WELL_KNOWN}{tail}"


def _resource_path(path: str) -> str:
    return path.rstrip("/")


def _protected(path: str) -> list[tuple[str, TrustedIssuer]]:
    """경로가 같은 보호 자원의 `(자원 URI, 발급자)` — 메타데이터와 챌린지가 같은 목록을 본다."""
    from sandcorp_kit.auth.issuer import resources

    issuers = trusted_issuers()
    pairs = [(i.audience, i) for i in issuers if not i.local]
    local = next((i for i in issuers if i.local), None)
    if local is not None:
        pairs += [(uri, local) for uri in resources()]
    wanted = _resource_path(path)
    return [
        (uri, issuer)
        for uri, issuer in pairs
        if _resource_path(urllib.parse.urlsplit(uri).path) == wanted
    ]


def _advertised(found: Sequence[tuple[str, TrustedIssuer]]) -> list[str]:
    """그 자원에 청할 수 있다고 알리는 이름(발급자별 합집합). 키트 자신은 `AUTH["SCOPES"]`."""
    names: set[str] = set()
    for _, issuer in found:
        # 설정 점검(E011·E013)을 지나지 않는 값(`register_issuer`)도 있어 여기서 거른다.
        names.update(
            scope_names(auth_settings().scopes if issuer.local else issuer.scopes_supported)
        )
    return sorted(names)


def www_authenticate(
    resource: str, error: str | None = None, *, scopes: Sequence[str] | None = None
) -> str:
    """Bearer 챌린지. `scopes` 를 안 주면 그 자원의 메타데이터 `scopes_supported` 와 같은 목록이고,
    비면 `scope=` 를 싣지 않는다."""
    if scopes is None:
        scopes = _advertised(_protected(urllib.parse.urlsplit(resource).path))
    fields = [f'error="{error}"'] if error else []
    if scopes:
        fields.append(f'scope="{" ".join(scopes)}"')
    fields.append(f'resource_metadata="{metadata_url(resource)}"')
    return "Bearer " + ", ".join(fields)


def outside_scope_name(request: HttpRequest | None, scope: str) -> str | None:
    """거부 응답(403 헤더·MCP `data.scope`·REST 문장)에 싣는 `scope` 의 이름.

    요청에 붙은 검증된 토큰(`ACCESS_TOKEN_ATTR` — 앱의 주체 해석기를 써도 `BearerMiddleware` 가
    붙인다)의 발급자가 아는 이름이다. 하나로 못 정하거나 실을 수 없는 이름이면 None(싣지 않는다).
    토큰이 없으면 바꿀 근거가 없어 `scope` 그대로다."""
    access = cast(AccessToken | None, getattr(request, ACCESS_TOKEN_ATTR, None))
    if access is None:
        return scope
    name = access.issuer.outside_scope(scope)
    return name if is_scope_token(name) else None


def insufficient_scope_challenge(resource: str, name: str | None) -> str:
    """403 챌린지. `name` 은 `outside_scope_name` 의 값 — None 이면 `scope=` 를 싣지 않는다."""
    return www_authenticate(resource, "insufficient_scope", scopes=[] if name is None else [name])


# `ON_BEARER_REJECTED` 가 받는 사유 — 닫힌 목록(spec/modules/auth.md 「토큰 검증」·「주체」).
# `missing`·`outside_protected_paths`·`unverified` 는 MCP 입구가 토큰을 못 받은 까닭이고, `other` 는
# 공개 `register_check` 가 이 목록 밖의 사유로 거부한 토큰이다(보안 기록에는 원래 사유가 남는다).
# 나머지는 보안 기록 `meta.reason` 과 같다.
BearerRejection = Literal[
    "malformed",
    "untrusted_issuer",
    "typ",
    "alg",
    "unknown_kid",
    "claims",
    "signature",
    "issuer",
    "audience",
    "expired",
    "not_yet_valid",
    "unmapped_subject",
    "inactive_user",
    "unknown_client",
    "revoked",
    "other",
    "missing",
    "outside_protected_paths",
    "unverified",
]
BEARER_REJECTION_REASONS: frozenset[str] = frozenset(get_args(BearerRejection))


class InvalidToken(NotPermitted):
    """Bearer 토큰을 받지 않았다(RFC 6750 `invalid_token`). 까닭은 보안 기록에만."""

    code = "invalid_token"
    status = 401

    def __init__(self, message: str = "", *, resource: str = "", reason: str = "") -> None:
        super().__init__(message)
        self.resource = resource
        self.reason = reason

    def headers(self) -> dict[str, str]:
        if not self.resource:
            return {}
        return {"WWW-Authenticate": www_authenticate(self.resource, self.code)}


def _default_resource() -> str:
    issuers = trusted_issuers()
    return issuers[0].audience if issuers else ""


def reject(reason: str, resource: str = "") -> InvalidToken:
    return refuse(
        InvalidToken(
            "토큰을 받을 수 없다", resource=resource or _default_resource(), reason=reason
        ),
        "auth.token.rejected",
        reason,
    )


def notify_bearer_rejected(request: HttpRequest, reason: str) -> None:
    """`AUTH["ON_BEARER_REJECTED"](request, reason)` — 401 을 내기 직전, 입구마다 한 번 부른다.

    훅은 응답을 바꾸지 못한다: 예외(경로가 풀리지 않는 것 포함)는 삼키고 클래스 이름만 남긴다
    (예외 문장에는 요청의 자격 증명이 섞일 수 있다). 토큰 원문·클레임은 인자로 넘기지 않는다."""
    try:
        path = auth_settings().on_bearer_rejected
        if path:
            known = reason if reason in BEARER_REJECTION_REASONS else "other"
            cast(Callable[[HttpRequest, str], object], import_string(str(path)))(request, known)
    except Exception as failure:
        log.warning(
            "AUTH['ON_BEARER_REJECTED'] 훅이 %s 로 실패했다(응답은 그대로)", type(failure).__name__
        )


def _first_federated_hook() -> Callable[[AccessToken], AbstractBaseUser | None] | None:
    hook = auth_settings().on_first_federated_login
    if not hook:
        return None
    return cast(Callable[[AccessToken], "AbstractBaseUser | None"], import_string(str(hook)))


def _require_allowed(access: AccessToken) -> None:
    """`ALLOW_FEDERATED_USER(access) -> bool` — 외부 발급자의 사람 토큰마다 부른다. `True` 만
    들이고, 예외(경로가 풀리지 않는 것 포함)·그 밖의 값은 403 `forbidden` 과 보안 기록."""
    path = auth_settings().allow_federated_user
    if not path:
        return
    try:
        hook = cast(Callable[[AccessToken], object], import_string(str(path)))
        allowed = hook(access) is True
    except Exception as error:  # 닫는다 — 로그에는 예외 클래스 이름만(메시지에 값이 섞일 수 있다)
        log.warning("ALLOW_FEDERATED_USER 훅이 %s 로 실패해 거부했다", type(error).__name__)
        allowed = False
    if not allowed:
        raise refuse(
            NotPermitted("이 토큰의 사용자는 허용되지 않는다"),
            "auth.federated.refused",
            "not_allowed",
            meta={"issuer": access.issuer.iss} | session.audit_identifier("sub", access.sub),
        )


def federated_user(access: AccessToken) -> AbstractBaseUser:
    """`(iss, sub)` 로 사용자. 없으면 가입 정책에 묻고, 그것도 없으면 `unmapped_subject`.
    외부 발급자는 그 전에 `ALLOW_FEDERATED_USER` 가 들인 주체만 본다.

    키트 자신이 발급한 토큰은 `sub` 가 사용자 pk 다."""
    if access.issuer.local:
        from django.contrib.auth import get_user_model

        local = (
            get_user_model().objects.filter(pk=access.sub).first() if access.sub.isdigit() else None
        )
        if local is None or not local.is_active:
            raise reject("inactive_user", access.issuer.audience)
        return local
    _require_allowed(access)
    row = (
        FederatedSubject.objects.select_related("user")
        .filter(iss=access.issuer.iss, sub=access.sub)
        .first()
    )
    user = row.user if row is not None else _first_connection(access)
    if not user.is_active:
        raise reject("inactive_user", access.issuer.audience)
    return user


def _first_connection(access: AccessToken) -> AbstractBaseUser:
    """처음 보는 `(iss, sub)` — 가입 정책(`ON_FIRST_FEDERATED_LOGIN`)이 정한 사용자에 묶는다.

    같은 주체의 첫 요청 둘이 동시에 오면 훅은 잠금 밖에서 둘 다 돌고(그래서 **멱등**이어야 한다),
    행 만들기는 하나만 이긴다. 진 쪽은 유일 제약 위반을 500 으로 내지 않고 `(iss, sub)` 를
    다시 읽어, 이긴 행의 사용자가 이 요청의 훅이 낸 사용자와 같으면 그 사용자를 쓰고
    다르면 `unmapped_subject`.
    """
    hook = _first_federated_hook()
    created = hook(access) if hook is not None else None
    if created is None:
        raise reject("unmapped_subject", access.issuer.audience)
    from sandcorp_kit.core.clock import now

    try:
        with transaction.atomic():
            FederatedSubject.objects.create(
                iss=access.issuer.iss, sub=access.sub, user=created, created_at=now()
            )
    except IntegrityError:
        # 잠금 읽기는 MySQL REPEATABLE READ 에서도 이긴 쪽의 커밋을 본다(일반 읽기는 옛 스냅숏).
        # PostgreSQL 은 바깥 트랜잭션이 REPEATABLE READ 면 잠금 읽기도 옛 스냅숏이라 행이 안 보여
        # 아래 `raise` 로 IntegrityError 가 올라간다(기본 READ COMMITTED 는 안전).
        with transaction.atomic():
            winner = (
                FederatedSubject.objects.select_for_update()
                .filter(iss=access.issuer.iss, sub=access.sub)
                .first()
            )
        if winner is None:  # 유일 제약 말고 다른 까닭의 위반 — 숨기지 않는다
            raise
        if winner.user_id != created.pk:
            raise reject("unmapped_subject", access.issuer.audience) from None
    return created


def federated_client(access: AccessToken) -> FederatedClient:
    client = FederatedClient.objects.filter(
        iss=access.issuer.iss, client_id=access.client_id, active=True
    ).first()
    if client is None:
        raise reject("unknown_client", access.issuer.audience)
    return client


def client_scopes(client: FederatedClient, tenant_id: str) -> frozenset[str]:
    rows = ClientRoleAssignment.objects.filter(client=client, tenant_id=tenant_id).values_list(
        "role__scopes", flat=True
    )
    return normalize(scope for scopes in rows for scope in scopes)


def _user_principal(access: AccessToken, user: AbstractBaseUser) -> Principal:
    tenant = current_tenant_or_none()
    base = Principal(
        iss=access.issuer.iss,
        sub=access.sub,
        kind="user",
        via="api",
        user_id=str(user.pk),
        client_id=access.client_id,
        display=user.get_username(),
    )
    if tenant is None:
        return base
    membership = Membership.objects.filter(tenant=tenant, user_id=user.pk).first()
    if membership is not None and membership.status != Membership.Status.ACTIVE:
        raise TenantForbidden("멤버십이 활성 상태가 아니다")
    if membership is None and tenancy() == "multi":
        raise TenantForbidden("이 테넌트의 멤버십이 없다")
    from dataclasses import replace

    return replace(
        base,
        tenant_id=tenant.pk,
        membership_id=None if membership is None else membership.pk,
        scopes=frozenset()
        if membership is None
        else delegated_scopes(access.scopes, membership.pk),
    )


def _client_principal(access: AccessToken, client: FederatedClient) -> Principal:
    tenant = current_tenant_or_none()
    return Principal(
        iss=access.issuer.iss,
        sub=access.sub,
        kind="client",
        via="api",
        client_id=access.client_id,
        tenant_id=None if tenant is None else tenant.pk,
        scopes=frozenset()
        if tenant is None
        else intersect(access.scopes, client_scopes(client, tenant.pk)),
        display=client.name or client.client_id,
    )


def authenticate(request: HttpRequest, access: AccessToken) -> None:
    """검증한 토큰을 요청에 붙인다 — 테넌트 후보와, 문맥이 정해진 뒤 주체를 만드는 함수."""
    setattr(request, ACCESS_TOKEN_ATTR, access)
    if access.tenant:
        setattr(request, TOKEN_CLAIMS_ATTR, {TOKEN_CLAIM: access.tenant})
    if access.is_client:
        client = federated_client(access)
        setattr(request, TOKEN_PRINCIPAL_ATTR, lambda: _client_principal(access, client))
    else:
        user = federated_user(access)
        setattr(request, TOKEN_PRINCIPAL_ATTR, lambda: _user_principal(access, user))


# 인가 서버 엔드포인트는 자원이 아니다 — 토큰은 그 뷰가 스스로 본다(userinfo).
_NOT_RESOURCES = ("/oauth/", "/.well-known/")


def audience_for(path: str) -> str | None:
    """요청 경로의 자기 자원 URI(`AUTH["RESOURCES"]`). 없으면 issuer 설정의 `audience`."""
    from sandcorp_kit.auth.issuer import resource_for_path

    return resource_for_path(path)


class BearerMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        token = bearer_token(request)
        if (
            token is not None
            and not request.path.startswith(_NOT_RESOURCES)
            and bearer_applies(request.path)  # 보호 경로 밖의 Bearer 는 읽지 않고 통과
        ):
            audience = audience_for(request.path)
            try:
                try:
                    access = validate_access_token(token, audience=audience)
                except TokenRejected as error:
                    raise reject(error.reason, audience or "") from error
                authenticate(request, access)
            except KitError as error:
                if isinstance(error, InvalidToken) and error.reason:
                    notify_bearer_rejected(request, error.reason)
                return answer(request, error)
        return self.get_response(request)


@require_GET
def protected_resource_metadata(request: HttpRequest, rest: str = "") -> JsonResponse:
    """RFC 9728 보호 자원 메타데이터. 자원은 `TRUSTED_ISSUERS[*].audience` 와 자기 `RESOURCES`."""
    found = _protected("/" + rest if rest else "")
    if not found:
        raise NotFound("보호 자원이 없다")
    body: dict[str, object] = {
        "resource": found[0][0],
        "authorization_servers": sorted({issuer.iss for _, issuer in found}),
        "bearer_methods_supported": ["header"],
    }
    scopes = _advertised(found)
    if scopes:  # RFC 9728: 빈 목록은 싣지 않는다
        body["scopes_supported"] = scopes
    return JsonResponse(body)


def resource_urls() -> list[URLPattern]:
    """`path("", include(resource_urls()))` — 사이트 뿌리에 둔다."""
    return [
        path(WELL_KNOWN.lstrip("/"), protected_resource_metadata, name="kit-protected-resource"),
        path(
            WELL_KNOWN.lstrip("/") + "/",
            protected_resource_metadata,
            name="kit-protected-resource-slash",
        ),
        path(
            WELL_KNOWN.lstrip("/") + "/<path:rest>",
            protected_resource_metadata,
            name="kit-protected-resource-path",
        ),
    ]
