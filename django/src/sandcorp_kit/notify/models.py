"""`Template`·`Message`(spec/modules/notify.md). 둘 다 테넌트로 갈린다."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, ClassVar

from django.db import models

from sandcorp_kit.core import phone
from sandcorp_kit.core.encfields import EncryptedField
from sandcorp_kit.core.errors import InvalidArgs, KitConfigError
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantManager, TenantScoped


class ChannelKind(models.TextChoices):
    ALIMTALK = "alimtalk"
    SMS = "sms"
    LMS = "lms"
    EMAIL = "email"


# 받는이가 전화번호인 채널(M0.2 ⑥ — `core.phone` 으로 읽고 채널 정책으로 거른다).
PHONE_CHANNELS = frozenset({ChannelKind.SMS, ChannelKind.LMS, ChannelKind.ALIMTALK})


class Template(TenantScoped):
    class Purpose(models.TextChoices):
        INFO = "info"
        AD = "ad"

    key = models.CharField(max_length=100)
    channel = models.CharField(max_length=16, choices=ChannelKind.choices)
    subject = models.CharField(max_length=200, blank=True, default="")
    # 변수는 `#{이름}`(알림톡 문법).
    body = models.TextField()
    purpose = models.CharField(max_length=8, choices=Purpose.choices, default=Purpose.INFO)

    class KakaoStatus(models.TextChoices):
        PENDING = "pending"  # 심사 대기
        APPROVED = "approved"
        REJECTED = "rejected"

    # 알림톡만: 카카오 템플릿 코드·심사 상태·버튼, 실패 때 키트가 보낼 SMS/LMS 대체 문구.
    kakao_template_code = models.CharField(max_length=100, blank=True, default="")
    kakao_status = models.CharField(
        max_length=16, choices=KakaoStatus.choices, default=KakaoStatus.PENDING
    )
    buttons = models.JSONField(default=list, blank=True)
    fallback_template = models.TextField(blank=True, default="")

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_notify_template_key")
        ]

    def __str__(self) -> str:
        return self.key

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 서명을 그대로 넘긴다
        if self.channel == ChannelKind.ALIMTALK and self.purpose == self.Purpose.AD:
            # 광고성 내용이 일부라도 있으면 알림톡 불가(카카오 심사 가이드).
            raise InvalidArgs(
                "광고성 알림톡 템플릿은 저장할 수 없다", fields={"purpose": ["alimtalk_ad"]}
            )
        super().save(*args, **kwargs)


PROVIDER_KEY = models.Case(
    models.When(models.Q(provider_id="") | models.Q(account_id=""), then=models.Value(None)),
    default=models.F("provider_id"),
    output_field=models.CharField(max_length=200),
)


class Message(TenantScoped):
    class Status(models.TextChoices):
        QUEUED = "queued"
        SENDING = "sending"
        ACCEPTED = "accepted"  # 대행사·메일 서버가 받음
        DELIVERED = "delivered"  # 최종 전달 확인
        FAILED = "failed"
        CANCELLED = "cancelled"
        UNKNOWN = "unknown"  # 보냈는지 알 수 없음 — 사람 확인 대기

    recipient = models.CharField(max_length=254)
    channel = models.CharField(max_length=16, choices=ChannelKind.choices)
    template = models.ForeignKey(Template, on_delete=models.PROTECT, related_name="+")
    vars = models.JSONField(default=dict, blank=True)
    # 만들 때 그린 제목·본문. 발송 전 오류(변수 누락)는 여기서 난다.
    subject = models.CharField(max_length=200, blank=True, default="")
    body = models.TextField()
    due_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    attempts = models.PositiveIntegerField(default=0)
    provider_id = models.CharField(max_length=200, blank=True, default="")
    # 첫 발송 전에 고정한 (어댑터, 계정 ID) — 재시도·조회·상태·웹훅은 이 계정으로(M0.1).
    # 빈 값은 미배정(`kit_slots unassigned`/`assign`).
    adapter = models.CharField(max_length=64, blank=True, default="", db_default="")
    account_id = models.CharField(max_length=200, blank=True, default="", db_default="")
    idempotency_key = models.CharField(max_length=200)
    # 정규 별칭(M0.2 ⑥) — 기본 멱등 키를 canonical 받는이로 계산한 값. 멱등 키를 직접 준 행은 NULL.
    default_alias = models.CharField(max_length=200, null=True, blank=True)  # noqa: DJ001 — NULL 끼리는 유일 제약에 안 걸린다
    error = models.TextField(blank=True, default="")
    related_type = models.CharField(max_length=100, blank=True, default="")
    related_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    # 알림톡 실패 뒤 키트가 만든 SMS/LMS 면 원 메시지. 원 메시지 하나에 대체는 하나(유일).
    fallback_of = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="fallback"
    )

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "idempotency_key"], name="kit_notify_message_idempotency"
            ),
            models.UniqueConstraint(
                fields=["tenant", "default_alias"], name="kit_notify_message_alias"
            ),
            # 웹훅 본문 id 의 조회 범위 — 같은 테넌트 두 계정의 겹친 바깥 id 가 섞이지 않는다.
            # 빈 provider_id·account_id 는 NULL 로 바꿔 서로 걸리지 않게(조건부 유일은 MySQL 이
            # 못 만든다 — models.W036).
            models.UniqueConstraint(
                "tenant",
                "adapter",
                "account_id",
                PROVIDER_KEY,
                name="kit_notify_message_provider_id",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.channel}:{self.pk}"


def opt_out_key(recipient: str) -> str:
    """수신 거부의 저장·대조 모양 — 읽히는 번호는 `canonical`, 이메일·못 읽는 값은 원문(M0.2 ⑥)."""
    try:
        return phone.read(recipient).canonical
    except phone.InvalidPhone:
        return recipient


def _recipient(value: object) -> str:
    if not isinstance(value, str):
        raise KitConfigError("OptOut.recipient 에는 식이 아니라 문자열만 쓴다 — 정규화할 수 없다")
    return opt_out_key(value)


def _with_key(values: dict[str, Any]) -> dict[str, Any]:  # Any: ORM 키워드 값
    return {k: _recipient(v) if k == "recipient" else v for k, v in values.items()}


_NORMALIZED: ContextVar[bool] = ContextVar("kit_notify_optout_normalized", default=False)


class OptOutQuerySet(models.QuerySet["OptOut"]):
    """기본 매니저로 가는 쓰기 길마다 `recipient` 를 `opt_out_key` 로 — `create`·`get_or_create`·
    `update_or_create`(조회 키도)·`bulk_create`·`bulk_update`·`update`. `_base_manager`·raw SQL 은
    거치지 않는다(이전·시험의 옛 모양 행 만들기에만 쓴다)."""

    # Any: Django QuerySet 메서드 서명을 그대로 넘긴다.
    def get_or_create(self, defaults: Any = None, **kwargs: Any) -> tuple[OptOut, bool]:
        return super().get_or_create(
            defaults=None if defaults is None else _with_key(dict(defaults)), **_with_key(kwargs)
        )

    def update_or_create(
        self, defaults: Any = None, create_defaults: Any = None, **kwargs: Any
    ) -> tuple[OptOut, bool]:
        return super().update_or_create(
            defaults=None if defaults is None else _with_key(dict(defaults)),
            create_defaults=None if create_defaults is None else _with_key(dict(create_defaults)),
            **_with_key(kwargs),
        )

    def bulk_create(self, objs: Any, *args: Any, **kwargs: Any) -> list[OptOut]:
        objs = list(objs)
        for obj in objs:
            obj.recipient = _recipient(obj.recipient)
        create = super().bulk_create
        return create(objs, *args, **kwargs)  # check_tenancy: allow — scoped_bulk_create 가 부른다

    def bulk_update(self, objs: Any, fields: Any, *args: Any, **kwargs: Any) -> int:
        objs, fields = list(objs), list(fields)
        if "recipient" in fields:
            for obj in objs:
                obj.recipient = _recipient(obj.recipient)
        token = _NORMALIZED.set(True)  # 안에서 부르는 update 의 Case 식은 위에서 정규화한 값이다
        try:
            change = super().bulk_update
            return change(objs, fields, *args, **kwargs)  # check_tenancy: allow — scoped 가 부른다
        finally:
            _NORMALIZED.reset(token)

    def update(self, **kwargs: Any) -> int:
        values = kwargs if _NORMALIZED.get() else _with_key(kwargs)
        return super().update(**values)  # check_tenancy: allow — scoped_update 가 부른다


class OptOutManager(TenantManager["OptOut"]):
    _queryset_class = OptOutQuerySet


class OptOut(TenantScoped):
    """수신 거부. (테넌트, 받는이) 하나가 그 테넌트의 모든 광고 채널 거부다.

    번호는 `canonical` 로 저장한다 — `save` 와 기본 매니저의 쓰기 길 전부(`OptOutQuerySet`).
    못 읽는 옛 값·이메일은 원문 그대로 — 대조는 `canonical` + 원문(`notify.service.opted_out`).
    """

    recipient = models.CharField(max_length=254)
    created_at = models.DateTimeField(auto_now_add=True)

    objects: ClassVar[OptOutManager] = OptOutManager()

    def save(self, *args: Any, **kwargs: Any) -> None:  # Any: Model.save 서명을 그대로 넘긴다
        self.recipient = opt_out_key(self.recipient)
        super().save(*args, **kwargs)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "recipient"], name="kit_notify_optout_recipient"
            )
        ]

    def __str__(self) -> str:
        return self.recipient


class OptOutMerge(TenantScoped):
    """`OptOut` 병합 기록(비가역 이전 — 원래 표기는 여기에만 남는다, M0.2 ⑥ 「옮기기」)."""

    kept_id = models.BigIntegerField()
    kept_recipient = models.CharField(max_length=254)
    merged_recipient = models.CharField(max_length=254)
    merged_created_at = models.DateTimeField()
    migration = models.CharField(max_length=100)
    at = models.DateTimeField()

    def __str__(self) -> str:
        return f"{self.merged_recipient} → {self.kept_recipient}"


class WebhookEndpoint(models.Model):
    """대행사 결과 웹훅 주소 하나 — URL 의 id 가 테넌트·대행사·비밀을 정한다.

    `TenantScoped` 가 아니다: 웹훅 요청에는 테넌트 문맥이 없고, 이 행이 문맥을 정한다.
    """

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+")
    provider = models.CharField(max_length=32)
    # 이 주소가 묶인 `notify.channel` 어댑터·계정 ID — 본문 id 는 이 계정의 기록에서만 찾는다.
    adapter = models.CharField(max_length=64, blank=True, default="", db_default="")
    account_id = models.CharField(max_length=200, blank=True, default="", db_default="")
    # 등록 때 키트가 무작위로 만든다. 어떤 출력에도 나가지 않고, 저장은 봉인한다(`EncryptedField`).
    secret = EncryptedField()

    kit_fields: ClassVar[FieldRules] = {"secret": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"{self.provider}:{self.pk}"
