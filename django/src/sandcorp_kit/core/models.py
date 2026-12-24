"""`Tenant`·`Membership`·`TenantScoped`(spec/modules/core.md)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, ClassVar, Self, TypeVar

from django.conf import settings
from django.core.exceptions import FieldDoesNotExist
from django.db import models

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import CrossTenantReference
from sandcorp_kit.core.ids import new_ulid


class Tenant(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active"
        SUSPENDED = "suspended"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    slug = models.SlugField(max_length=63, unique=True)
    name = models.CharField(max_length=200)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    settings = models.JSONField(default=dict, blank=True)

    def __str__(self) -> str:
        return self.slug


class Membership(models.Model):
    """테넌트와 내부 사용자의 관계. 역할은 perm 이 붙인다."""

    class Status(models.TextChoices):
        INVITED = "invited"
        ACTIVE = "active"
        DISABLED = "disabled"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="kit_memberships"
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.INVITED)
    # 마지막으로 `disabled` 가 된 시각(되살려도 남는다). 이보다 먼저 만든 초대는 쓸 수 없다.
    # `save` 가 적는다 — `QuerySet.update(status=…)` 로 끄면 남지 않는다.
    disabled_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "user"], name="kit_core_membership_unique")
        ]

    def __str__(self) -> str:
        return f"{self.tenant_id}:{self.user_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 의 서명을 그대로 넘긴다
        fields: Iterable[str] | None = kwargs.get("update_fields")
        if self.status == self.Status.DISABLED and (fields is None or "status" in fields):
            self.disabled_at = now()
            if fields is not None:
                kwargs["update_fields"] = [*fields, "disabled_at"]
        super().save(*args, **kwargs)


_S = TypeVar("_S", bound="TenantScoped")


class TenantManager(models.Manager[_S]):
    """기본 매니저. 문맥 테넌트로 거른다(문맥이 없으면 `NoTenantContext`).

    역참조·M2M 관리자도 이 매니저를 쓴다. `_base_manager` 는 Django 기본(거르지 않음)으로 둔다.
    """

    def get_queryset(self) -> models.QuerySet[_S]:
        return super().get_queryset().filter(tenant_id=current_tenant().pk)


class TenantScoped(models.Model):
    """테넌트로 갈리는 모델의 바탕.

    격리 경계는 「교차 테넌트 FK 가 생기지 않는다」는 불변식이다. `save` 가 테넌트·FK 대상을
    검사하고, 대량 변경은 `sandcorp_kit.core.scoped` 의 헬퍼로만 한다.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+")

    objects: ClassVar[TenantManager[Self]] = TenantManager()

    class Meta:
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 의 서명을 그대로 넘긴다
        tenant = current_tenant()
        if self.tenant_id is None:
            self.tenant = tenant
        elif self.tenant_id != tenant.pk:
            raise CrossTenantReference("tenant: 문맥 테넌트와 다른 테넌트로 저장할 수 없다")
        manager = type(self)._base_manager  # check_tenancy: allow — 다른 테넌트 행을 찾아 거부
        if self.pk is not None and manager.filter(pk=self.pk).exclude(tenant_id=tenant.pk).exists():
            raise CrossTenantReference("pk: 다른 테넌트의 행을 덮어쓸 수 없다")
        update_fields: Iterable[str] | None = kwargs.get("update_fields")
        check_references(type(self), tenant.pk, [self], update_fields)
        super().save(*args, **kwargs)

    @classmethod
    def unscoped(cls, *, reason: str) -> models.QuerySet[Self]:
        """관리자 전용 우회 — 테넌트로 거르지 않는 QuerySet.

        부를 때마다 감사 `core.unscoped` 1건. 까닭(`reason`)이 비면 `InvalidArgs`.
        """
        from django.apps import apps
        from django.core.exceptions import ImproperlyConfigured

        from sandcorp_kit.core.errors import InvalidArgs

        if not reason.strip():
            raise InvalidArgs("unscoped() 에는 까닭이 필요하다", fields={"reason": ["required"]})
        if not apps.is_installed("sandcorp_kit.audit"):
            raise ImproperlyConfigured("unscoped() 는 감사(kit_audit)가 있어야 쓴다")
        from sandcorp_kit.audit.record import record_change

        record_change(
            "core.unscoped",
            target_type=cls._meta.label_lower,
            target_id="",
            changes={},
            meta={"reason": reason},
        )
        return cls._base_manager.all()  # check_tenancy: allow — unscoped 본체(감사에 남긴다)


def has_tenant(model: type[models.Model]) -> bool:
    """`tenant` FK(→ `Tenant`)를 가진 모델 — `TenantScoped` 와 `Membership` 같은 것."""
    try:
        field = model._meta.get_field("tenant")
    except FieldDoesNotExist:
        return False
    return isinstance(field, models.ForeignKey) and field.related_model is Tenant


def tenant_foreign_keys(model: type[models.Model]) -> list[models.ForeignKey[Any, Any]]:
    """대상이 테넌트를 가진 모델(`has_tenant`)인 정방향 FK(`tenant` 자신은 빼고)."""
    return [
        f
        for f in model._meta.concrete_fields
        if isinstance(f, models.ForeignKey)
        and isinstance(f.related_model, type)
        and has_tenant(f.related_model)
    ]


def check_references(
    model: type[models.Model],
    tenant_id: str,
    objs: Iterable[models.Model],
    fields: Iterable[str] | None = None,
) -> None:
    """`objs` 의 FK 가 가리키는 행이 모두 `tenant_id` 테넌트에 있는지 본다(FK 하나에 질의 하나)."""
    names = None if fields is None else set(fields)
    objs = list(objs)
    for fk in tenant_foreign_keys(model):
        if names is not None and fk.name not in names and fk.attname not in names:
            continue
        ids = {getattr(o, fk.attname) for o in objs} - {None}
        check_reference_ids(fk, tenant_id, ids)


def check_reference_ids(
    fk: models.ForeignKey[Any, Any], tenant_id: str, ids: Iterable[object]
) -> None:
    wanted = {fk.target_field.to_python(i) for i in ids}
    if not wanted:
        return
    target = fk.related_model
    assert isinstance(target, type) and has_tenant(target)
    manager = target._base_manager  # check_tenancy: allow — 대상 테넌트를 직접 비교한다
    same = models.Q(tenant_id=tenant_id)
    if target._meta.get_field("tenant").null:  # 테넌트 없는 행(예: 전역 역할)은 모두가 쓴다
        same |= models.Q(tenant__isnull=True)
    found = manager.filter(same, pk__in=wanted).count()
    if found != len(wanted):
        raise CrossTenantReference(f"{fk.name}: 다른 테넌트의 행을 가리킬 수 없다")


class Outbox(models.Model):
    """커밋 뒤 보낼 외부 효과 한 건(spec/modules/core.md 「Outbox」).

    업무 변경과 같은 트랜잭션에서 `outbox.enqueue` 로 쓴다. 워커만 상태를 바꾼다.
    테넌트로 갈리지만 `TenantScoped` 가 아니다 — 워커가 모든 테넌트의 행을 집는다.
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        SENDING = "sending"
        DONE = "done"
        DEAD = "dead"
        UNKNOWN = "unknown"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    topic = models.CharField(max_length=100)
    payload = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=200)
    due_at = models.DateTimeField()
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=8)
    locked_until = models.DateTimeField(null=True, blank=True)
    # 앞 시도가 닿았을 수 있다 — 다음 시도는 `lookup` 부터(재집기 뒤 조회가 일시 실패한 행, E1 #80).
    lookup_first = models.BooleanField(default=False, db_default=False)
    last_error = models.TextField(blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["status", "due_at"], name="kit_core_outbox_due"),
        ]
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["topic", "idempotency_key"], name="kit_core_outbox_idempotency"
            )
        ]

    def __str__(self) -> str:
        return f"{self.topic}:{self.idempotency_key}"


class WorkerHeartbeat(models.Model):
    """`kit_worker` 박동. `/readyz` 가 90초 안의 박동을 본다."""

    worker_id = models.CharField(primary_key=True, max_length=100)
    at = models.DateTimeField()

    def __str__(self) -> str:
        return self.worker_id


GLOBAL_SCOPE = "*"


class OpsSettings(models.Model):
    """운영 설정 값 — 범위(전역 `"*"`·테넌트 id)마다 행 하나(spec/modules/core.md 「운영 설정」).

    쓰기는 `core.ops.update_ops_settings`·`migrate_values` 만 한다(상태 쓰기 검사기가 막는다).
    유일 키는 기본 키와 `scope_key` 둘뿐이어야 한다 — MySQL `ON DUPLICATE KEY` 가 모든 유일 키에
    걸리므로 셋째가 생기면 다른 키 충돌을 빈 갱신으로 삼킨다.
    """

    scope_key = models.CharField(max_length=26)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    values = models.JSONField(default=dict, blank=True)
    version = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "운영 설정"
        verbose_name_plural = "운영 설정"
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["scope_key"], name="kit_core_opssettings_scope_key")
        ]

    def __str__(self) -> str:
        return f"ops:{self.scope_key}"


class OpsSettingChange(models.Model):
    """운영 설정 이력 — 바꾼 이름 하나에 행 하나."""

    scope_key = models.CharField(max_length=26)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    name = models.CharField(max_length=100)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    actor_user_id = models.CharField(max_length=64, blank=True, default="")
    actor_sub = models.CharField(max_length=200, blank=True, default="")
    via = models.CharField(max_length=16)
    reason = models.TextField(blank=True, default="")
    at = models.DateTimeField()

    class Meta:
        verbose_name = "운영 설정 이력"
        verbose_name_plural = "운영 설정 이력"
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["scope_key", "name"], name="kit_core_opschange_name"),
        ]

    def __str__(self) -> str:
        return f"{self.scope_key}:{self.name}"


class ProcessedEvent(models.Model):
    """구독 배달 처리 기록 — 영속 tombstone(지우지 않는다, spec/modules/core.md 「구독」).

    `event_key` 는 `(tenant, source, name, group, event_id)` 정규 직렬화의 SHA-256 —
    `core.events.event_key`. 다섯 칸은 조회·운영용이다.
    """

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    event_key = models.CharField(max_length=64)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    source = models.CharField(max_length=200)
    name = models.CharField(max_length=100)
    group = models.CharField(max_length=100, db_column="subscriber_group")
    event_id = models.CharField(max_length=200)
    processed_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["event_key"], name="kit_core_processedevent_key")
        ]

    def __str__(self) -> str:
        return f"{self.name}:{self.group}:{self.event_id}"


class SlotBinding(TenantScoped):
    """테넌트 바인딩(M0.1) — `per_tenant` 자리의 키 하나를 계정 별칭에 묶는다.

    비밀은 두지 않는다(계정 옵션은 설정 `ADAPTERS`). 저장은 `core.ext.bindings.bind()` 하나로만 —
    DB 에 직접 들어온 행도 해석 때 같은 경계(②)를 지난다.
    """

    slot = models.CharField(max_length=100)
    key = models.CharField(max_length=64, blank=True, default="")  # 단수 자리는 ""
    adapter = models.CharField(max_length=64)
    account = models.CharField(max_length=64)
    updated_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "slot", "key"], name="kit_core_slotbinding_key"
            )
        ]

    def __str__(self) -> str:
        return f"{self.slot}[{self.key}]={self.adapter}/{self.account}"
