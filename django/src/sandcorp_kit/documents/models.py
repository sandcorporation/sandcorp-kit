"""`Document`(spec/modules/documents.md 「모델」).

상태 칸(`Document.status`)은 `service` 의 전이표로만 쓴다(조건부 UPDATE). 번호는 테넌트·종류·
연도별 연번이고 `(tenant, type, number)`·`(tenant, type, year, seq)` 가 유일하다 — 발행은 테넌트 행
잠금 아래서 다음 번호를 정한다(`service._allocate`).
"""

from __future__ import annotations

from typing import ClassVar

from django.db import models

from sandcorp_kit.core.fields import FieldRule, FieldRules
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.storage.models import StoredFile


class Document(TenantScoped):
    """발행한 문서 하나. `data` 는 발행 때 스냅숏이라 원본이 바뀌어도 같은 판이 다시 그려진다.

    `draft` 는 번호를 받았고 아직 PDF 가 없다(렌더링 실패·진행 중). `issued` 는 PDF(`file`)와 해시
    (`sha256`)가 있다. `signed` 는 서명 요청 하나가 그 판에 서명을 마쳤다(더는 바뀌지 않는다).
    `void` 는 무효 — 번호는 남고 다시 쓰이지 않는다."""

    class Status(models.TextChoices):
        DRAFT = "draft"
        ISSUED = "issued"
        SIGNED = "signed"
        VOID = "void"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    type = models.CharField(max_length=32)
    key = models.CharField(max_length=191)
    year = models.PositiveSmallIntegerField()
    seq = models.PositiveIntegerField()
    number = models.CharField(max_length=40)
    ref = models.CharField(max_length=191, blank=True, default="")
    template_version = models.PositiveIntegerField()
    data = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    file = models.ForeignKey(
        StoredFile, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, blank=True, default="")
    # 다시 발행(`reissue`)할 때마다 1 씩 오른다 — 서명 요청이 묶인 판(해시와 같이 본다).
    revision = models.PositiveIntegerField(default=1, db_default=1)
    pages = models.PositiveIntegerField(default=0)
    render_attempts = models.PositiveIntegerField(default=0)
    render_error = models.CharField(max_length=32, blank=True, default="")
    created_by = models.CharField(max_length=191)
    created_at = models.DateTimeField()
    issued_at = models.DateTimeField(null=True, blank=True)
    void_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=200, blank=True, default="")

    # 데이터 스냅숏에는 금액·이름·연락처가 들어갈 수 있다 — 기록·내보내기에서 가린다.
    kit_fields: ClassVar[FieldRules] = {"data": FieldRule(secret=True)}
    kit_display: ClassVar[str] = "number"

    class Meta:
        constraints = [  # noqa: RUF012 — Django Meta
            models.UniqueConstraint(fields=["tenant", "key"], name="kit_documents_key"),
            models.UniqueConstraint(
                fields=["tenant", "type", "number"], name="kit_documents_number"
            ),
            models.UniqueConstraint(
                fields=["tenant", "type", "year", "seq"], name="kit_documents_seq"
            ),
        ]
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "status", "created_at"], name="kit_documents_status"),
            models.Index(fields=["tenant", "type", "ref"], name="kit_documents_ref"),
        ]

    def __str__(self) -> str:
        return self.number


class SignRequest(TenantScoped):
    """서명 요청(spec/modules/documents.md 「전자서명」). 발행 문서의 **그 판**(해시·`revision`)에
    묶인다. 링크 토큰·확인 코드·열람 증표는 해시(HMAC)만 저장하고, 연락처·이름은 기록·내보내기에서
    가린다."""

    class Status(models.TextChoices):
        SENT = "sent"
        VIEWED = "viewed"
        SIGNED = "signed"
        DECLINED = "declined"
        EXPIRED = "expired"
        LOCKED = "locked"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="sign_requests")
    document_sha256 = models.CharField(max_length=64)
    document_revision = models.PositiveIntegerField()
    signer_name = models.CharField(max_length=100)
    signer_contact = models.CharField(max_length=254)
    contact_kind = models.CharField(max_length=8)
    token_hash = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SENT)
    expires_at = models.DateTimeField()
    # 연락처 통제 확인 — 코드(6자리)는 해시만, 5분, 틀림 누적 5회면 locked, 재발송 시간당 3회
    code_hash = models.CharField(max_length=64, blank=True, default="")
    code_expires_at = models.DateTimeField(null=True, blank=True)
    code_failures = models.PositiveSmallIntegerField(default=0)
    code_sends = models.PositiveSmallIntegerField(default=0)
    code_window_start = models.DateTimeField(null=True, blank=True)
    code_verified_at = models.DateTimeField(null=True, blank=True)
    # 코드를 확인한 뒤 문서 열람·서명에 쓰는 짧은 증표(30분)
    access_hash = models.CharField(max_length=64, blank=True, default="")
    access_expires_at = models.DateTimeField(null=True, blank=True)
    served_at = models.DateTimeField(
        null=True, blank=True
    )  # 서명할 문서(그 해시의 PDF)를 내보낸 때
    viewed_at = models.DateTimeField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    created_by = models.CharField(max_length=191)
    created_at = models.DateTimeField()
    # 완료본 — 원본 + 서명 쪽 + 증적 쪽
    completed_file = models.ForeignKey(
        StoredFile, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    completed_sha256 = models.CharField(max_length=64, blank=True, default="")
    completed_at = models.DateTimeField(null=True, blank=True)
    complete_attempts = models.PositiveIntegerField(default=0)
    # 교부 — 완료본 내려받기 링크(30일)를 notify 로 보낸 기록
    download_hash = models.CharField(max_length=64, blank=True, default="")
    download_expires_at = models.DateTimeField(null=True, blank=True)
    delivery_message_id = models.CharField(max_length=26, blank=True, default="")
    delivered_at = models.DateTimeField(null=True, blank=True)
    downloads = models.PositiveIntegerField(default=0)

    kit_fields: ClassVar[FieldRules] = {
        "signer_name": FieldRule(secret=True),
        "signer_contact": FieldRule(secret=True),
        "token_hash": FieldRule(secret=True),
        "code_hash": FieldRule(secret=True),
        "access_hash": FieldRule(secret=True),
        "download_hash": FieldRule(secret=True),
    }
    kit_display: ClassVar[str] = "id"

    class Meta:
        indexes = [  # noqa: RUF012 — Django Meta
            models.Index(fields=["tenant", "document", "status"], name="kit_sign_document"),
            models.Index(fields=["tenant", "status", "expires_at"], name="kit_sign_expiry"),
        ]

    def __str__(self) -> str:
        return self.pk


class Signature(TenantScoped):
    """서명 한 건 — 동의 문구(판 포함)·방식·접속 정보·확인한 판의 해시를 그대로 남긴다."""

    class Method(models.TextChoices):
        DRAW = "draw"
        TYPED = "typed"

    id = models.CharField(primary_key=True, max_length=26, default=new_ulid, editable=False)
    request = models.OneToOneField(SignRequest, on_delete=models.PROTECT, related_name="signature")
    method = models.CharField(max_length=8, choices=Method.choices)
    image = models.ForeignKey(
        StoredFile, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    typed_name = models.CharField(max_length=100, blank=True, default="")
    ip = models.CharField(max_length=45, blank=True, default="")
    user_agent = models.CharField(max_length=255, blank=True, default="")
    signed_at = models.DateTimeField()
    consent_text = models.TextField()
    consent_version = models.CharField(max_length=32)
    document_sha256 = models.CharField(max_length=64)
    contact_verified_at = models.DateTimeField()

    kit_fields: ClassVar[FieldRules] = {
        "typed_name": FieldRule(secret=True),
        "ip": FieldRule(secret=True),
        "user_agent": FieldRule(secret=True),
    }
    kit_display: ClassVar[str] = "id"

    def __str__(self) -> str:
        return self.pk
