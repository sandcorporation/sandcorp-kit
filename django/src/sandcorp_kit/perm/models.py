"""`Role`·`RoleAssignment`·`Invite`(spec/modules/perm.md 「데이터 모델」).

앞의 둘은 `TenantScoped` 가 아니다 — `Role.tenant` 가 null 이면 전역 역할이고, 배정은 멤버십으로
테넌트에 묶인다. 조회는 `sandcorp_kit.perm.roles` 가 테넌트를 명시해서 한다.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.models import Membership, Tenant, TenantScoped


class Role(models.Model):
    # null 이면 전역 역할(코드 선언, 화면에서 고치지 못한다).
    tenant = models.ForeignKey(
        Tenant, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    key = models.CharField(max_length=63)
    name = models.CharField(max_length=200)
    # 스코프 패턴 목록(정렬, 겹침 없음). 와일드카드 `<자원>.*`·`*` 를 쓸 수 있다.
    scopes = models.JSONField(default=list)
    # 기본 역할(owner·admin·staff·viewer).
    system = models.BooleanField(default=False)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_perm_role_unique")
        ]

    def __str__(self) -> str:
        return self.key

    @property
    def is_global(self) -> bool:
        return self.tenant_id is None


class RoleAssignment(models.Model):
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="kit_roles")
    role = models.ForeignKey(Role, on_delete=models.PROTECT, related_name="assignments")
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    granted_at = models.DateTimeField(default=now)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["membership", "role"], name="kit_perm_assignment_unique"
            )
        ]

    def __str__(self) -> str:
        return f"{self.membership_id}:{self.role_id}"


class Invite(TenantScoped):
    """초대 링크 한 장 — 한 번만 쓴다(`sandcorp_kit.perm.invites`). 토큰은 해시만 둔다."""

    token_hash = models.CharField(max_length=64, unique=True)
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="+")
    # 초대한 사람(살펴보기에 보여 준다). 사람이 아닌 주체가 만들었으면 null.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    # 만든 주체가 멤버십으로 움직였으면 그 멤버십 — 받을 때 아직 줄 수 있는지 다시 본다.
    inviter = models.ForeignKey(
        Membership, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    # 만든 때 주체가 owner 였는가(`inviter` 가 없는 운영 명령·클라이언트 몫).
    by_owner = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=now)
    expires_at = models.DateTimeField()
    canceled_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    used_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    def __str__(self) -> str:
        return f"{self.tenant_id}:{self.pk}"
