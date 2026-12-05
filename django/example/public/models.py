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


class SeedStamp(models.Model):
    """시드를 마지막으로 깐 때의 시드 코드 판(한 줄) — 배포가 판이 다르면 초기화를 한 번 돌린다.

    전역 표 — 테넌트가 없고, 매일 초기화가 지우지 않는다.
    """

    version = models.CharField(max_length=64)
    seeded_at = models.DateTimeField()

    def __str__(self) -> str:
        return self.version
