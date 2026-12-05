"""시험 전용 모델. 마이그레이션 없이 시험 DB 에 만들어진다(run_syncdb)."""

from __future__ import annotations

from django.db import models
from django.db.models import Q

from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.phone import PhoneNumberField
from sandcorp_kit.core.transitions import (
    ANY,
    DONE,
    FAILED,
    LEASED,
    NOW,
    OPEN,
    Edge,
    StateMachine,
)


class Ticket(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        RUNNING = "running"
        DONE = "done"
        FAILED = "failed"
        DEAD = "dead"

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.IntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=50, blank=True, default="")

    def __str__(self) -> str:
        return f"Ticket {self.pk} {self.status}"


TICKET = StateMachine(
    Ticket,
    kinds={"pending": OPEN, "running": LEASED, "done": DONE, "failed": FAILED, "dead": FAILED},
    initial={"pending"},
    edges={
        # 임대 만료일 때만 running 을 다시 집는다(Outbox·ImportJob 의 회수 식 꼴).
        "claim": Edge(
            {"pending", "running"},
            "running",
            where=~Q(status="running") | Q(locked_until__isnull=True) | Q(locked_until__lte=NOW),
        ),
        "finish": Edge({"running"}, "done"),
        "fail": Edge(ANY, "failed"),
        "requeue": Edge({"failed", "dead"}, "pending", manual=True),
    },
)


class Contact(models.Model):
    """`PhoneNumberField` 입구(M0.2 ⑥ 「모델·관리 입력」)."""

    name = models.CharField(max_length=50, default="")
    phone = PhoneNumberField(blank=True, default="")

    def __str__(self) -> str:
        return self.name


class InquiryDraft(TenantScoped):
    """문의 본문을 복사해 둔 앱 표(예: AI 초안) — 문의 파기에 연결을 더한 쪽(M16 Q06 시험)."""

    inquiry_id = models.CharField(max_length=26)
    text = models.TextField(blank=True, default="")

    def __str__(self) -> str:
        return self.inquiry_id


class InquiryNote(TenantScoped):
    """같은 사본 표인데 파기 연결을 **안 더한** 쪽 — 문의가 지워져도 남는다는 대조(M16 Q06 시험)."""

    inquiry_id = models.CharField(max_length=26)
    text = models.TextField(blank=True, default="")

    def __str__(self) -> str:
        return self.inquiry_id
