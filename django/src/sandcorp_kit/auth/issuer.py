"""인가 서버의 발급·회수(spec/modules/auth.md 「인가 서버」).

- 액세스 토큰: EdDSA at+jwt 10분. `aud` 는 요청한 `resource` 하나, `gv` 는 발급 때의 grant 판.
- 리프레시 토큰: 불투명 30일, 쓸 때마다 회전, 쓴 토큰을 다시 내면 패밀리 폐기.
- 회수: `revoke_grants` 가 `GrantVersion.version += 1` 과 리프레시 패밀리 폐기를 한 트랜잭션에서.
  발급(`lock_grant_version`)과 회수는 같은 행을 `FOR UPDATE` 로 잠가 직렬화한다.
- 키트 자신은 `TrustedIssuer(key_source=keys.public_key)` 로 자원 서버 검증에 들어가고,
  `check_grant_version` 이 `gv` 를 현재 판과 비교한다(시각 비교 없음).
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, cast

import jwt
from django.db import transaction
from django.db.models import F, Q
from django.db.models.signals import post_save

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth import keys
from sandcorp_kit.auth.conf import (
    AUTHORIZATION_SERVER,
    auth_settings,
    modes,
    refresh_reuse_grace,
)
from sandcorp_kit.auth.crypto import derive_secret, hash_secret, new_secret
from sandcorp_kit.auth.models import (
    GrantVersion,
    OAuthClient,
    RefreshToken,
    RefreshTokenFamily,
)
from sandcorp_kit.auth.tokens import (
    ACCESS_TOKEN_TYP,
    AccessToken,
    TokenRejected,
    TrustedIssuer,
    register_check,
    register_issuer,
)
from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Membership, Tenant

if TYPE_CHECKING:
    from django.contrib.auth.models import User as AbstractBaseUser

ACCESS_TTL = 600
REFRESH_TTL = 30 * 24 * 3600
CODE_TTL = 300
JWKS_PATH = "/oauth/jwks.json"


def enabled() -> bool:
    return AUTHORIZATION_SERVER in modes()


def issuer_url() -> str:
    value = auth_settings().issuer
    if not isinstance(value, str) or not value.startswith(("https://", "http://")):
        from django.core.exceptions import ImproperlyConfigured

        raise ImproperlyConfigured("SANDCORP_KIT['AUTH']['ISSUER'] 가 없다")
    return value.rstrip("/")


def resources() -> list[str]:
    """등록된 자원(RFC 8707 `resource`)의 정규 URI. 발급 토큰의 `aud` 는 이 중 하나."""
    return [str(uri) for uri in cast(Sequence[str], auth_settings().resources)]


def resource_for_path(path: str) -> str | None:
    """요청 경로가 속한 자기 자원(경로 접두가 가장 긴 것). 없으면 None."""
    best: tuple[int, str] | None = None
    for uri in resources():
        prefix = urllib.parse.urlsplit(uri).path.rstrip("/")
        if (path == prefix or path.startswith(prefix + "/")) and (
            best is None or len(prefix) > best[0]
        ):
            best = (len(prefix), uri)
    return None if best is None else best[1]


def local_issuer() -> TrustedIssuer | None:
    if not enabled():
        return None
    found = resources()
    return TrustedIssuer(
        iss=issuer_url(),
        jwks_uri=issuer_url() + JWKS_PATH,
        audience=found[0] if found else "",
        algorithms=("EdDSA",),
        key_source=keys.public_key,
    )


def lock_grant_version(user_id: int | str, client: OAuthClient, tenant: Tenant) -> int:
    """발급 쪽: 판을 읽고 행을 잠근다(바깥 트랜잭션이 끝날 때까지). 행이 없으면 1 로 만든다."""
    GrantVersion.objects.get_or_create(user_id=user_id, client=client, tenant=tenant)
    row = GrantVersion.objects.select_for_update().get(
        user_id=user_id, client=client, tenant=tenant
    )
    return row.version


def current_grant_version(user_id: int | str, client: OAuthClient, tenant: Tenant) -> int:
    row = GrantVersion.objects.filter(user_id=user_id, client=client, tenant=tenant).first()
    return 1 if row is None else row.version


def revoke_grants(
    *,
    reason: str,
    user_id: int | str | None = None,
    client: OAuthClient | None = None,
    tenant_id: str | None = None,
) -> int:
    """조건에 맞는 grant 를 모두 회수한다 — 판 +1, 리프레시 패밀리 폐기. 회수한 판 행 수."""
    where = Q()
    if user_id is not None:
        where &= Q(user_id=user_id)
    if client is not None:
        where &= Q(client=client)
    if tenant_id is not None:
        where &= Q(tenant_id=tenant_id)
    with transaction.atomic():
        ids = list(
            GrantVersion.objects.select_for_update()
            .filter(where)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        GrantVersion.objects.filter(pk__in=ids).update(version=F("version") + 1)
        RefreshTokenFamily.objects.filter(where, revoked_at__isnull=True).update(
            revoked_at=now(), revoke_reason=reason
        )
    return len(ids)


def mint_access_token(
    *,
    user: AbstractBaseUser,
    client: OAuthClient,
    tenant: Tenant,
    scope: str,
    resource: str,
    grant_version: int,
) -> str:
    row = keys.active_key("EdDSA")
    issued = int(now().timestamp())
    claims = {
        "iss": issuer_url(),
        "sub": str(user.pk),
        "aud": resource,
        "scope": scope,
        "client_id": client.client_id,
        "tenant": tenant.slug,
        "jti": ids.token_urlsafe(16),
        "iat": issued,
        "exp": issued + ACCESS_TTL,
        "gv": grant_version,
    }
    return jwt.encode(
        claims,
        keys.private_key(row),
        algorithm="EdDSA",
        headers={"kid": row.kid, "typ": ACCESS_TOKEN_TYP},
    )


def _refresh_hash(value: str) -> str:
    return hash_secret("refresh:" + value)


def successor_of(value: str) -> str:
    """유예를 켠 발급자에서 `value` 다음 리프레시 토큰의 문자열 — 옛 토큰만 알면 다시 정해진다."""
    return derive_secret("refresh-next", value)


def new_refresh_token(family: RefreshTokenFamily, *, rotated_from: str | None = None) -> str:
    """새 리프레시 토큰. `rotated_from`(회전으로 쓴 옛 토큰)이 있고 유예가 켜져 있으면 그 옛
    토큰에서 정해지는 값을 쓴다 — 유예 안에 옛 토큰이 다시 오면 같은 값을 돌려주기 위해서다."""
    grace = refresh_reuse_grace()
    value = successor_of(rotated_from) if grace and rotated_from else new_secret()
    RefreshToken.objects.create(
        family=family,
        token_hash=_refresh_hash(value),
        expires_at=now() + timedelta(seconds=REFRESH_TTL),
    )
    return value


def find_refresh_token(
    value: str, client: OAuthClient | None = None
) -> tuple[RefreshToken, bool] | None:
    """리프레시 토큰 행을 잠가 찾는다 → `(행, 유예 재전송인가)`. 이미 쓴 토큰이면 재사용 — 유예
    안이고 후속 토큰이 아직 안 쓰였고 낸 쪽이 그 패밀리의 클라이언트(`client`)면 재전송(후속
    토큰을 그대로), 아니면 패밀리 폐기 + None."""
    row = (
        RefreshToken.objects.select_for_update()
        .select_related("family", "family__client", "family__user", "family__tenant")
        .filter(token_hash=_refresh_hash(value))
        .first()
    )
    if row is None:
        return None
    family = row.family
    if family.revoked_at is not None:
        return None
    if row.used_at is not None:
        if client is not None and family.client_id == client.pk and _is_graced_replay(row, value):
            return row, True
        family.revoked_at = now()
        family.revoke_reason = "reuse"
        family.save(update_fields=["revoked_at", "revoke_reason"])
        record_security(
            "auth.token.reuse_detected",
            "refresh_reuse",
            meta={"client_id": family.client.client_id, "family": family.pk},
        )
        return None
    if row.expires_at <= now():
        return None
    return row, False


def _is_graced_replay(row: RefreshToken, value: str) -> bool:
    grace = refresh_reuse_grace()
    if not grace or row.used_at is None:
        return False
    if now() - row.used_at > timedelta(seconds=grace):
        return False
    successor = RefreshToken.objects.select_for_update().filter(
        family=row.family, token_hash=_refresh_hash(successor_of(value))
    )
    return successor.filter(used_at__isnull=True, expires_at__gt=now()).exists()


def check_grant_version(access: AccessToken) -> None:
    """키트가 발급한 토큰의 `gv` 가 현재 판과 같아야 한다. 꺼진 클라이언트도 거부."""
    if not access.issuer.local:
        return
    gv = access.claims.get("gv")
    if not isinstance(gv, int) or isinstance(gv, bool) or not access.tenant:
        raise TokenRejected("claims")
    if not access.sub.isdigit():
        raise TokenRejected("claims")
    row = (
        GrantVersion.objects.filter(
            user_id=access.sub,
            client__client_id=access.client_id,
            client__active=True,
            tenant__slug=access.tenant,
        )
        .values_list("version", flat=True)
        .first()
    )
    if row is None or gv != row:
        raise TokenRejected("revoked")


def _membership_saved(sender: type[Membership], instance: Membership, **kwargs: object) -> None:
    if instance.status != Membership.Status.ACTIVE:
        revoke_grants(reason="membership", user_id=instance.user_id, tenant_id=instance.tenant_id)


def _user_saved(
    sender: type[AbstractBaseUser], instance: AbstractBaseUser, **kwargs: object
) -> None:
    if not instance.is_active:
        revoke_grants(reason="user_inactive", user_id=instance.pk)


def _client_saved(sender: type[OAuthClient], instance: OAuthClient, **kwargs: object) -> None:
    if not instance.active:
        revoke_grants(reason="client_inactive", client=instance)


def install() -> None:
    """앱 준비 때 한 번: 자기 issuer 와 `gv` 검사를 자원 서버 검증에 걸고, 멤버십 정지·사용자
    비활성·클라이언트 정지를 즉시 회수에 잇는다."""
    from django.contrib.auth import get_user_model

    register_issuer(local_issuer)
    register_check(check_grant_version)
    post_save.connect(_membership_saved, sender=Membership, dispatch_uid="kit_auth_gv_membership")
    post_save.connect(_user_saved, sender=get_user_model(), dispatch_uid="kit_auth_gv_user")
    post_save.connect(_client_saved, sender=OAuthClient, dispatch_uid="kit_auth_gv_client")
