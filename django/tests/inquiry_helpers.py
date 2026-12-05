"""문의함 시험 도우미 — 테넌트 둘·주체·직원 역할."""

from __future__ import annotations

from dataclasses import dataclass

from django.db import connection
from django.test import Client

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.models import Role
from tests.people import login, member

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}

NAME = "홍길동"
EMAIL = "hong@example.com"
PHONE = "010-1234-5678"
BODY = "수업 시간표를 알고 싶습니다. 비밀 내용 abc123"
INPUT = {"name": NAME, "email": EMAIL, "phone": PHONE, "body": BODY, "kind": "general"}
PLAIN = (NAME, EMAIL, PHONE, "+821012345678", BODY, "비밀 내용")


def principal(tenant: Tenant, *scopes: str, sub: str = "u1") -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=sub,
        kind="user",
        via="web",
        user_id=sub,
        tenant_id=tenant.pk,
        scopes=frozenset(scopes),
    )


@dataclass
class Sites:
    hanbit: Tenant
    dasom: Tenant

    def staff(self, *scopes: str, tenant: Tenant | None = None, name: str = "kim") -> Client:
        """그 스코프만 가진 직원 세션. 역할 키는 이름·스코프로 정한다."""
        site = tenant or self.hanbit
        key = f"inq_{name}_{site.slug}"
        Role.objects.create(tenant=site, key=key, name=key, scopes=sorted(scopes))
        return login(member(site, f"{name}_{site.slug}", key))


def raw_rows() -> list[tuple[object, ...]]:
    """문의 표의 모든 열을 DB 에서 그대로 읽는다(복호 없이)."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT * FROM kit_inquiry_inquiry")
        return [tuple(row) for row in cursor.fetchall()]


def raw_text() -> str:
    return "\n".join(str(value) for row in raw_rows() for value in row)
