"""`Template`·`Message`(spec/modules/notify.md). 둘 다 테넌트로 갈린다."""

from typing import Any, ClassVar

from django.db import models

from sandcorp_kit.core import phone
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantScoped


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
        ]

    def __str__(self) -> str:
        return f"{self.channel}:{self.pk}"


def opt_out_key(recipient: str) -> str:
    """수신 거부의 저장·대조 모양 — 읽히는 번호는 `canonical`, 이메일·못 읽는 값은 원문(M0.2 ⑥)."""
    try:
        return phone.read(recipient).canonical
    except phone.InvalidPhone:
        return recipient


class OptOut(TenantScoped):
    """수신 거부. (테넌트, 받는이) 하나가 그 테넌트의 모든 광고 채널 거부다.

    번호는 `canonical` 로 저장한다(`save`). 못 읽는 옛 값·이메일은 원문 그대로 — 대조는
    `canonical` + 원문(`notify.service.opted_out`).
    """

    recipient = models.CharField(max_length=254)
    created_at = models.DateTimeField(auto_now_add=True)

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
    # 등록 때 키트가 무작위로 만든다. 어떤 출력에도 나가지 않는다.
    secret = models.CharField(max_length=128)

    kit_fields: ClassVar[FieldRules] = {"secret": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"{self.provider}:{self.pk}"
