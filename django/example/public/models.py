from django.db import models


class Counter(models.Model):
    """IP·창 단위 카운터(키는 IP 해시 — 원본 IP 를 저장하지 않는다). 전역 표 — 테넌트가 없다."""

    key = models.CharField(max_length=96, unique=True)
    count = models.PositiveIntegerField(db_default=0)
    expires_at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return self.key


class VisitorTenant(models.Model):
    """방문자 한 명의 임시 테넌트(시드 복제) — 만료되면 지운다."""

    tenant = models.OneToOneField("kit_core.Tenant", on_delete=models.PROTECT, related_name="+")
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField()

    def __str__(self) -> str:
        return f"visitor {self.tenant_id}"
