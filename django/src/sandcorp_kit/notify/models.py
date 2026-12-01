"""`Template`·`Message`(spec/modules/notify.md). 둘 다 테넌트로 갈린다."""

from django.db import models

from sandcorp_kit.core.models import TenantScoped


class ChannelKind(models.TextChoices):
    ALIMTALK = "alimtalk"
    SMS = "sms"
    LMS = "lms"
    EMAIL = "email"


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

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_notify_template_key")
        ]

    def __str__(self) -> str:
        return self.key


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
    error = models.TextField(blank=True, default="")
    related_type = models.CharField(max_length=100, blank=True, default="")
    related_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "idempotency_key"], name="kit_notify_message_idempotency"
            )
        ]

    def __str__(self) -> str:
        return f"{self.channel}:{self.pk}"
