"""인가 서버의 발급·회수(spec/modules/auth.md 「인가 서버」).

- 액세스 토큰: EdDSA at+jwt 10분. `aud` 는 요청한 `resource` 하나, `gv` 는 발급 때의 grant 판.
- 리프레시 토큰: 불투명 30일, 쓸 때마다 회전, 쓴 토큰을 다시 내면 패밀리 폐기. 저장은 상태 백엔드
  (`core.state.refresh_store()` — db·redis·memory) 포트 하나다. 여기는 해시·유예·감사만 쥔다.
- 회수: `revoke_grants` 가 `GrantVersion.version += 1` 과 리프레시 패밀리 폐기를 한 트랜잭션에서.
  발급(`lock_grant_version`)과 회수는 같은 행을 `FOR UPDATE` 로 잠가 직렬화한다.
- 키트 자신은 `TrustedIssuer(key_source=keys.public_key)` 로 자원 서버 검증에 들어가고,
  `check_grant_version` 이 `gv` 를 현재 판과 비교한다(시각 비교 없음).
"""

from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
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
from sandcorp_kit.auth.models import GrantVersion, OAuthClient
from sandcorp_kit.auth.tokens import (
    ACCESS_TOKEN_TYP,
    AccessToken,
    TokenRejected,
    TrustedIssuer,
    register_check,
    register_issuer,
)
from sandcorp_kit.core import ids, state
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.state import FamilyInfo, FamilySpec, Outcome

if TYPE_CHECKING:
    from django.contrib.auth.models import User as AbstractBaseUser

_log = logging.getLogger(__name__)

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
        state.refresh_store().revoke_matching(
            reason=reason,
            at=now(),
            user_pk=None if user_id is None else str(user_id),
            client_pk=None if client is None else str(client.pk),
            tenant_pk=None if tenant_id is None else str(tenant_id),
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


def refresh_hash(value: str) -> str:
    return hash_secret("refresh:" + value)


def successor_of(value: str) -> str:
    """유예를 켠 발급자에서 `value` 다음 리프레시 토큰의 문자열 — 옛 토큰만 알면 다시 정해진다."""
    return derive_secret("refresh-next", value)


def start_refresh_family(
    *,
    user_pk: int | str,
    client: OAuthClient,
    tenant: Tenant,
    scope: str,
    resource: str,
    auth_time: int,
) -> str:
    """새 패밀리와 첫 리프레시 토큰 → 토큰 문자열."""
    value = new_secret()
    at = now()
    state.refresh_store().start_family(
        FamilySpec(
            client_pk=str(client.pk),
            user_pk=str(user_pk),
            tenant_pk=str(tenant.pk),
            scope=scope,
            resource=resource,
            auth_time=auth_time,
            created_at=at,
        ),
        token_hash=refresh_hash(value),
        expires_at=at + timedelta(seconds=REFRESH_TTL),
    )
    return value


def _replay_hash(value: str) -> str | None:
    return refresh_hash(successor_of(value)) if refresh_reuse_grace() else None


def find_refresh_token(value: str, client: OAuthClient) -> tuple[FamilyInfo, bool] | None:
    """쓸 수 있는 리프레시 토큰의 패밀리 → `(패밀리, 유예 재전송인가)`. 쓴 토큰이면 재사용 — 유예
    안이고 후속 토큰이 아직 안 쓰였고 낸 쪽이 그 패밀리의 클라이언트면 재전송(후속 토큰을 그대로),
    아니면 패밀리 폐기(백엔드가) + 보안 기록 + None."""
    presented = state.refresh_store().find(
        refresh_hash(value),
        client_pk=str(client.pk),
        at=now(),
        replay_hash=_replay_hash(value),
        grace_seconds=refresh_reuse_grace(),
    )
    return _judge(presented)


def rotate_refresh_token(value: str, client: OAuthClient) -> tuple[FamilyInfo, str] | None:
    """회전 — 옛 토큰을 쓴 것으로 표시하고 후속 토큰을 낸다 → `(패밀리, 후속 토큰 문자열)`.
    유예를 켠 발급자의 후속 토큰은 옛 토큰에서 정해지는 값이라 유예 안 재전송도 같은 값을 받는다."""
    grace = refresh_reuse_grace()
    successor = successor_of(value) if grace else new_secret()
    at = now()
    presented = state.refresh_store().rotate(
        refresh_hash(value),
        client_pk=str(client.pk),
        at=at,
        successor_hash=refresh_hash(successor),
        successor_expires_at=at + timedelta(seconds=REFRESH_TTL),
        grace_seconds=grace,
    )
    judged = _judge(presented)
    if judged is None:
        return None
    guard = _guard.get()
    if guard is not None and presented.outcome is Outcome.OK and presented.rotation_id:
        guard.rotations.append(
            _Rotation(
                refresh_hash(value), refresh_hash(successor), presented.rotation_id, judged[0].id
            )
        )
    return judged[0], successor


@dataclass(frozen=True, slots=True)
class _Rotation:
    token_hash: str
    successor_hash: str
    rotation_id: str
    family_id: str


@dataclass(slots=True)
class RotationGuard:
    """토큰 요청 하나가 한 회전들. 응답을 못 냈으면 `undo` 로 되돌린다."""

    rotations: list[_Rotation] = field(default_factory=list)

    def undo(self) -> None:
        """되돌린다 — 이 요청이 만든 회전만(표식), 후속을 받아 간 이가 없을 때만(백엔드가 본다).
        되돌렸으면 보안 기록을 남긴다(패밀리 id·이유만). 못 되돌려도(백엔드 장애) 원래 실패를
        가리지 않게 기록만 하고 넘어간다."""
        pending, self.rotations = self.rotations, []
        for rotation in pending:
            try:
                undone = state.refresh_store().undo_rotation(
                    rotation.token_hash,
                    successor_hash=rotation.successor_hash,
                    rotation_id=rotation.rotation_id,
                )
                if undone:
                    record_security(
                        "auth.token.rotation_undone",
                        "rotation_undone",
                        meta={"family": rotation.family_id},
                    )
            except Exception:
                _log.exception("리프레시 회전을 되돌리지 못했다")


_guard: ContextVar[RotationGuard | None] = ContextVar("kit_rotation_guard", default=None)


@contextmanager
def rotation_guard() -> Iterator[RotationGuard]:
    """토큰 요청을 감싼다. redis·memory 의 회전은 DB 트랜잭션 밖에서 바로 반영되므로, 블록이
    예외로 끝나면(응답 생성·커밋 실패) 이 안에서 한 회전을 되돌려 사용자가 같은 토큰으로 다시
    시도할 수 있게 한다. 응답이 오류(HTTP 4xx·5xx)로 끝나면 부르는 쪽이 `undo()` 를 부른다."""
    guard = RotationGuard()
    reset = _guard.set(guard)
    try:
        yield guard
    except BaseException:
        guard.undo()
        raise
    finally:
        _guard.reset(reset)


def _judge(presented: state.Presentation) -> tuple[FamilyInfo, bool] | None:
    if presented.outcome is Outcome.REUSED and presented.family is not None:
        owner = (
            OAuthClient.objects.filter(pk=presented.family.client_pk)
            .values_list("client_id", flat=True)
            .first()
        )
        record_security(
            "auth.token.reuse_detected",
            "refresh_reuse",
            meta={"client_id": owner, "family": presented.family.id},
        )
        return None
    if presented.family is None or presented.outcome is Outcome.INVALID:
        return None
    return presented.family, presented.outcome is Outcome.REPLAY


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
