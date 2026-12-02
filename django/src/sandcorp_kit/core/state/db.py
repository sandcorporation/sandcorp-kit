"""db 백엔드 — 기본. 지금 동작 그대로이고 새 마이그레이션이 없다(`kit_auth` 의 표를 쓴다).

회전은 토큰 행을 `SELECT … FOR UPDATE` 로 잠가 직렬화한다(`auth/issuer.py` 가 하던 일).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Q

from sandcorp_kit.core.state.ports import FamilyInfo, FamilySpec, Outcome, Presentation

if TYPE_CHECKING:
    from sandcorp_kit.auth.models import RefreshToken, RefreshTokenFamily

# `kit_auth` 모델은 쓸 때 import 한다 — 앱을 켜지 않은 환경(extras 없음)에서도 이 모듈은 import 된다
# (`core.checks` 가 키트 모듈을 모두 import 하고, redis·memory 백엔드는 `kit_auth` 가 필요 없다).


def _info(family: RefreshTokenFamily) -> FamilyInfo:
    return FamilyInfo(
        id=str(family.pk),
        client_pk=str(family.client_id),
        user_pk=str(family.user_id),
        tenant_pk=str(family.tenant_id),
        scope=family.scope,
        resource=family.resource,
        auth_time=family.auth_time,
        revoked=family.revoked_at is not None,
        revoke_reason=family.revoke_reason,
    )


class DbRefreshTokenStore:
    def start_family(
        self, spec: FamilySpec, *, token_hash: str, expires_at: datetime
    ) -> FamilyInfo:
        from sandcorp_kit.auth.models import RefreshToken, RefreshTokenFamily

        family = RefreshTokenFamily.objects.create(
            client_id=spec.client_pk,
            user_id=spec.user_pk,
            tenant_id=spec.tenant_pk,
            scope=spec.scope,
            resource=spec.resource,
            auth_time=spec.auth_time,
            created_at=spec.created_at,
        )
        RefreshToken.objects.create(family=family, token_hash=token_hash, expires_at=expires_at)
        return _info(family)

    def lookup(self, token_hash: str) -> FamilyInfo | None:
        from sandcorp_kit.auth.models import RefreshToken

        row = RefreshToken.objects.select_related("family").filter(token_hash=token_hash).first()
        return None if row is None else _info(row.family)

    def find(
        self,
        token_hash: str,
        *,
        client_pk: str,
        at: datetime,
        replay_hash: str | None = None,
        grace_seconds: int = 0,
    ) -> Presentation:
        with transaction.atomic():
            presentation, _ = self._evaluate(token_hash, client_pk, at, replay_hash, grace_seconds)
            return presentation

    def rotate(
        self,
        token_hash: str,
        *,
        client_pk: str,
        at: datetime,
        successor_hash: str,
        successor_expires_at: datetime,
        grace_seconds: int = 0,
    ) -> Presentation:
        from sandcorp_kit.auth.models import RefreshToken

        with transaction.atomic():
            replay_hash = successor_hash if grace_seconds else None
            presentation, row = self._evaluate(
                token_hash, client_pk, at, replay_hash, grace_seconds
            )
            if presentation.outcome is Outcome.OK and row is not None:
                row.used_at = at
                row.save(update_fields=["used_at"])
                RefreshToken.objects.create(
                    family=row.family, token_hash=successor_hash, expires_at=successor_expires_at
                )
            return presentation

    def undo_rotation(self, token_hash: str, *, successor_hash: str) -> bool:
        from sandcorp_kit.auth.models import RefreshToken

        with transaction.atomic():
            row = RefreshToken.objects.select_for_update().filter(token_hash=token_hash).first()
            successor = (
                None
                if row is None
                else RefreshToken.objects.select_for_update()
                .filter(token_hash=successor_hash, family_id=row.family_id, used_at__isnull=True)
                .first()
            )
            if row is None or row.used_at is None or successor is None:
                return False
            successor.delete()
            row.used_at = None
            row.save(update_fields=["used_at"])
            return True

    def _evaluate(
        self,
        token_hash: str,
        client_pk: str,
        at: datetime,
        replay_hash: str | None,
        grace_seconds: int,
    ) -> tuple[Presentation, RefreshToken | None]:
        from sandcorp_kit.auth.models import RefreshToken

        # 토큰·패밀리·클라이언트·사용자·테넌트 다섯 행을 한 번에 잠근다(포트로 옮기기 전
        # `find_refresh_token` 과 같다). 사용자·클라이언트 행을 잠가야 비활성·정지(사용자 행 →
        # GrantVersion → 패밀리 행)와 리프레시(토큰·패밀리 → GrantVersion)의 잠금 순서가 정해져
        # 교착하지 않는다. `_info` 가 안 읽어도 `select_related` 를 지우지 않는다.
        row = (
            RefreshToken.objects.select_for_update()
            .select_related("family", "family__client", "family__user", "family__tenant")
            .filter(token_hash=token_hash)
            .first()
        )
        if row is None:
            return Presentation(Outcome.INVALID), None
        family = row.family
        if family.revoked_at is not None:
            return Presentation(Outcome.INVALID), None
        same_client = str(family.client_id) == client_pk
        if row.used_at is not None:
            if same_client and self._graced_replay(row, at, replay_hash, grace_seconds):
                return Presentation(Outcome.REPLAY, _info(family)), None
            family.revoked_at = at
            family.revoke_reason = "reuse"
            family.save(update_fields=["revoked_at", "revoke_reason"])
            return Presentation(Outcome.REUSED, _info(family)), None
        if not same_client or row.expires_at <= at:
            return Presentation(Outcome.INVALID), None
        return Presentation(Outcome.OK, _info(family)), row

    def _graced_replay(
        self, row: RefreshToken, at: datetime, replay_hash: str | None, grace_seconds: int
    ) -> bool:
        from sandcorp_kit.auth.models import RefreshToken

        if not grace_seconds or replay_hash is None or row.used_at is None:
            return False
        if at - row.used_at > timedelta(seconds=grace_seconds):
            return False
        return (
            RefreshToken.objects.select_for_update()
            .filter(
                family=row.family,
                token_hash=replay_hash,
                used_at__isnull=True,
                expires_at__gt=at,
            )
            .exists()
        )

    def revoke_family(self, family_id: str, *, reason: str, at: datetime) -> bool:
        from sandcorp_kit.auth.models import RefreshTokenFamily

        return bool(
            RefreshTokenFamily.objects.filter(pk=family_id, revoked_at__isnull=True).update(
                revoked_at=at, revoke_reason=reason
            )
        )

    def revoke_matching(
        self,
        *,
        reason: str,
        at: datetime,
        user_pk: str | None = None,
        client_pk: str | None = None,
        tenant_pk: str | None = None,
    ) -> int:
        from sandcorp_kit.auth.models import RefreshTokenFamily

        where = Q(revoked_at__isnull=True)
        if user_pk is not None:
            where &= Q(user_id=user_pk)
        if client_pk is not None:
            where &= Q(client_id=client_pk)
        if tenant_pk is not None:
            where &= Q(tenant_id=tenant_pk)
        return RefreshTokenFamily.objects.filter(where).update(revoked_at=at, revoke_reason=reason)

    def client_pks_with_families(self) -> set[str]:
        from sandcorp_kit.auth.models import RefreshTokenFamily

        return {
            str(pk)
            for pk in RefreshTokenFamily.objects.values_list("client_id", flat=True).distinct()
        }

    def purge_expired(self, *, at: datetime) -> int:
        from sandcorp_kit.auth.models import RefreshToken, RefreshTokenFamily

        with transaction.atomic():
            deleted, _ = RefreshToken.objects.filter(expires_at__lte=at).delete()
            RefreshTokenFamily.objects.filter(tokens__isnull=True).delete()
        return deleted
