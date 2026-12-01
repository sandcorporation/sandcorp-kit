"""전역 역할 동기화 — `migrate` 끝(`post_migrate`)에 선언을 DB 로 옮긴다.

선언된 키는 만들거나 이름·스코프를 맞춘다. 선언에서 빠진 전역 역할은 배정이 없을 때만 지운다
(배정이 있으면 그대로 둔다 — 사람의 권한을 조용히 없애지 않는다).
"""

from __future__ import annotations

from django.db import DEFAULT_DB_ALIAS

from sandcorp_kit.perm.conf import declared_roles
from sandcorp_kit.perm.models import Role


def sync_roles(using: str = DEFAULT_DB_ALIAS) -> None:
    specs = declared_roles()
    roles = Role.objects.using(using)
    for spec in specs.values():
        roles.update_or_create(
            tenant=None,
            key=spec.key,
            defaults={"name": spec.name, "scopes": sorted(spec.scopes), "system": spec.system},
        )
    stale = roles.filter(tenant__isnull=True).exclude(key__in=list(specs))
    stale.filter(assignments__isnull=True).delete()


def on_post_migrate(using: str = DEFAULT_DB_ALIAS, **_: object) -> None:
    sync_roles(using)
