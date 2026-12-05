"""`Inquiry`(spec/modules/inquiry.md 「모델」).

이름·이메일·전화·연락처 원문·본문은 처음부터 봉인한 열(`EncryptedField`)이다 —
평문이 어느 열에도 없다.
키를 잃어도 목록은 무너지지 않는다(`on_failure="unreadable"` — 그 칸만 표지, 재저장해도 그대로).
`status` 는 `states.INQUIRIES` 전이표로만 쓴다. 회원 모델 FK 를 두지 않는다(`submitter_sub`).
"""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.encfields import EncryptedField
from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped

SCOPE_READ = "inquiry.read"
SCOPE_READ_CONTACT = "inquiry.read_contact"
SCOPE_HANDLE = "inquiry.handle"
SCOPE_IMPORT = "inquiry.import"


class Inquiry(TenantScoped):
    class Status(models.TextChoices):
        OPEN = "open"
        ANSWERED = "answered"
        CLOSED = "closed"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    # 회원이면 주체 `sub`, 익명이면 빈 글자.
    submitter_sub = models.CharField(max_length=191, blank=True, default="")
    name = EncryptedField(blank=True, default="", on_failure="unreadable")
    email = EncryptedField(blank=True, default="", on_failure="unreadable")
    phone = EncryptedField(blank=True, default="", on_failure="unreadable")
    # 연락처 원문 — 앱의 연락처가 자유 글(국제번호·내선·메신저 아이디가 섞인 글)일 때 그대로 둔다.
    # 이메일·전화로 읽히면 그 칸도 채우지만 원문은 그대로 남는다. 봉인 열이라 검색·필터·정렬이 없다.
    contact = EncryptedField(blank=True, db_default="", default="", on_failure="unreadable")
    body = EncryptedField(blank=True, default="", on_failure="unreadable")
    kind = models.CharField(max_length=32)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)
    received_at = models.DateTimeField()
    # 처리 표시·닫기 시각과 처리한 주체 `sub` — 전이표 간선이 같은 UPDATE 에서 쓴다.
    answered_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.CharField(max_length=191, blank=True, default="", db_default="")
    # 답장 메일의 notify `Message` id(FK 아님 — notify 가 없어도 모델은 선다). 비면 메일 없음.
    reply_message_id = models.BigIntegerField(null=True, blank=True)
    # 옛 앱에서 옮겨 온 행의 옛 행 번호 — 접수한 문의는 null. 테넌트 안 유일(다시 가져와도 한 행).
    # 빈 글자가 아니라 null 인 까닭: 유일 제약이 접수한 행들(옛 번호 없음)끼리 부딪히면 안 된다.
    external_ref = models.CharField(max_length=191, null=True, blank=True)  # noqa: DJ001

    # 연락처(이름·이메일·전화·연락처 원문)는 `inquiry.read_contact` 가 있어야 보인다.
    # 모두 마스킹해 내보낸다.
    # 봉인 열의 원문 열람은 전역 설정과 무관하게 사유가 필수다(`reveal_reason`).
    kit_fields: ClassVar[FieldRules] = {
        "name": FieldRule(read_scope=SCOPE_READ_CONTACT, pii="name", reveal_reason=True),
        "email": FieldRule(read_scope=SCOPE_READ_CONTACT, pii="email", reveal_reason=True),
        "phone": FieldRule(read_scope=SCOPE_READ_CONTACT, pii="phone", reveal_reason=True),
        "contact": FieldRule(read_scope=SCOPE_READ_CONTACT, pii="text", reveal_reason=True),
        "body": FieldRule(pii="text", reveal_reason=True),
    }

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(
                fields=["tenant", "external_ref"], name="kit_inquiry_external_ref"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "received_at"], name="kit_inquiry_status"),
            models.Index(fields=["tenant", "received_at"], name="kit_inquiry_received"),
        ]

    def __str__(self) -> str:
        return self.pk


class SubmitAttempt(TenantScoped):
    """접수 시도 표 — 창마다 한 행(`key` = `<IP 해시>:<창 번호>`). 원본 IP 는 어디에도 없다."""

    key = models.CharField(max_length=64)
    count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_inquiry_attempt_key"),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["expires_at"], name="kit_inquiry_attempt_expires"),
        ]

    def __str__(self) -> str:
        return self.key
