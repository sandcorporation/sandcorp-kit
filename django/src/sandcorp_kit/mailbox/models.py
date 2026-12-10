"""메일함 모델(spec/modules/mailbox.md 「데이터 모델」).

토큰(접근·갱신)은 처음부터 봉인한 열(`EncryptedField`)이고 필드 공개는 `secret` — 목록·admin·
내보내기에 나가지 않는다. `status` 는 `states.CONNECTIONS` 전이표로만 쓴다.
"""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.encfields import EncryptedField
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantScoped

SCOPE_MANAGE = "mailbox.manage"
SCOPE_READ = "mailbox.read"


class Provider(models.TextChoices):
    MICROSOFT = "microsoft"
    GOOGLE = "google"


class MailConnection(TenantScoped):
    class Status(models.TextChoices):
        CONNECTED = "connected"
        NEEDS_RECONNECT = "needs_reconnect"
        DISCONNECTED = "disconnected"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    provider = models.CharField(max_length=16, choices=Provider.choices)
    address = models.CharField(max_length=320)
    account_id = models.CharField(max_length=191)
    # `<공급자>:<account_id>` — 해제(`disconnected`)하면 null. 해제 아닌 줄끼리 전체 유일.
    live_account_key = models.CharField(max_length=220, null=True, blank=True)  # noqa: DJ001
    refresh_token = EncryptedField(blank=True, default="")
    access_token = EncryptedField(blank=True, default="")
    access_expires_at = models.DateTimeField(null=True, blank=True)
    scopes = models.JSONField(default=list)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.CONNECTED)
    reason = models.CharField(max_length=64, blank=True, default="")
    reason_at = models.DateTimeField(null=True, blank=True)
    connected_by = models.CharField(max_length=191)
    connected_at = models.DateTimeField()
    # 폴더 id → delta 시작점·`ok_at`(받기 길, G04).
    cursors = models.JSONField(default=dict)

    kit_fields: ClassVar[FieldRules] = {
        "refresh_token": FieldRule(secret=True),
        "access_token": FieldRule(secret=True),
    }

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["live_account_key"], name="kit_mailbox_live_account"),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status"], name="kit_mailbox_status"),
        ]

    def __str__(self) -> str:
        return self.pk

    def __repr__(self) -> str:  # 토큰이 든 열은 찍지 않는다
        return f"<MailConnection {self.pk} {self.provider} {self.status}>"


class MailConnectState(models.Model):
    """OAuth state 한 번 — 테넌트 행이 아니다(콜백은 테넌트 문맥 없이 이 줄에서 테넌트를 읽는다)."""

    class Intent(models.TextChoices):
        CONNECT = "connect"
        RECONNECT = "reconnect"
        EXTEND = "extend"

    nonce = models.CharField(max_length=64, unique=True)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="+")
    started_by = models.CharField(max_length=191)
    session_hash = models.CharField(max_length=64)
    provider = models.CharField(max_length=16, choices=Provider.choices)
    intent = models.CharField(max_length=16, choices=Intent.choices)
    connection = models.ForeignKey(
        MailConnection, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"{self.intent}:{self.provider}"
