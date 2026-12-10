"""Slack 연결 모델(spec/modules/slack.md 「데이터 모델」).

`SlackInstallation` 은 TenantScoped 가 아니다 — 서명된 본문의 `team.id` 로 테넌트를 정하려고 문맥
없이 team 으로 먼저 찾아야 한다. 봇 토큰은 봉인 열(`EncryptedField`)이고 필드 공개 규칙의
`secret` 이라 목록·감사·API 어디에도 나가지 않는다.
"""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.encfields import EncryptedField
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantScoped


class SlackInstallation(models.Model):
    class Status(models.TextChoices):
        CONNECTED = "connected"
        NEEDS_RECONNECT = "needs_reconnect"
        DISCONNECTED = "disconnected"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+")
    team_id = models.CharField(max_length=32)
    # 워크스페이스 이름(`oauth.v2.access` 의 `team.name`) — 다시 설치하면 갱신, 모르면 빈 글.
    team_name = models.CharField(max_length=191, blank=True, default="", db_default="")
    bot_token = EncryptedField()
    bot_user_id = models.CharField(max_length=32, blank=True, default="")
    # 설치한 Slack 사용자 id(이메일이 아니다).
    installed_by = models.CharField(max_length=32, blank=True, default="")
    installed_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.CONNECTED)
    # `needs_reconnect` 인 동안만 값이 있다 — 토큰이 무효가 된 까닭과 때. 까닭은 `invalid_auth`·
    # `app_uninstalled`·`tokens_revoked` 중 하나. 다시 연결하면 비운다.
    reconnect_reason = models.CharField(max_length=32, blank=True, default="", db_default="")
    reconnect_needed_at = models.DateTimeField(null=True, blank=True)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    # 살아 있는(해제 전) 줄에만 값이 있다 — 각각 유일. 해제 줄은 null 이라 부딪히지 않는다.
    live_team_id = models.CharField(max_length=32, null=True, blank=True, unique=True)
    live_tenant_id = models.CharField(max_length=26, null=True, blank=True, unique=True)

    kit_fields: ClassVar[FieldRules] = {"bot_token": FieldRule(secret=True)}

    def __str__(self) -> str:
        return f"{self.tenant_id}:{self.team_id}"

    @property
    def secret(self) -> str:
        """봇 토큰 — `SlackClient` 만 읽는다. `repr`·로그·감사에 쓰지 않는다."""
        return str(self.bot_token)


class SlackInstallState(models.Model):
    """OAuth 설치를 시작할 때 쓰는 1회용 state 줄 — TenantScoped 가 아니다.

    콜백은 테넌트 헤더가 없는 브라우저 이동이라 테넌트를 이 줄에서만 읽는다. `used_at` 은 조건부
    UPDATE 로 한 번만 채워진다.
    """

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    nonce = models.CharField(max_length=64, unique=True)
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="+")
    # 시작한 사람의 사용자 id(`Principal.user_id`).
    started_by = models.CharField(max_length=191)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.pk


class SlackCard(TenantScoped):
    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    installation = models.ForeignKey(
        SlackInstallation, on_delete=models.PROTECT, related_name="cards"
    )
    target_kind = models.CharField(max_length=64)
    target_id = models.CharField(max_length=191)
    channel = models.CharField(max_length=32)
    # 게시 전 null. (설치, 채널, ts) 가 유일 — 단추 눌림이 카드를 찾는 열쇠다.
    ts = models.CharField(max_length=32, null=True, blank=True)  # noqa: DJ001
    posted_at = models.DateTimeField(null=True, blank=True)
    # 만료로 올리지 않고 버린 때(`ts` 없는 채로). 보내기 실패 끝(dead)과 다르다.
    expired_at = models.DateTimeField(null=True, blank=True)
    last_state = models.CharField(max_length=64, blank=True, default="")
    draw_seq = models.PositiveIntegerField(default=0)
    drawn_seq = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["installation", "channel", "ts"], name="kit_slack_card_message"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(
                fields=["tenant", "target_kind", "target_id"], name="kit_slack_card_target"
            ),
        ]

    def __str__(self) -> str:
        return self.pk
