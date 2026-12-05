"""문의함 시험 도우미 — 테넌트 둘·주체·직원 역할."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from django.conf import settings
from django.db import connection
from django.test import Client, override_settings

from sandcorp_kit.core import crypto
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.inquiry.models import Inquiry
from sandcorp_kit.inquiry.service import Submission, submit
from sandcorp_kit.perm.models import Role
from tests.people import login, member

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}

NAME = "홍길동"
EMAIL = "hong@example.com"
PHONE = "010-1234-5678"
CONTACT = "카톡 hong_gd / +82 10-1234-5678 (내선 12)"
BODY = "수업 시간표를 알고 싶습니다. 비밀 내용 abc123"
INPUT = {"name": NAME, "email": EMAIL, "phone": PHONE, "body": BODY, "kind": "general"}
PLAIN = (NAME, EMAIL, PHONE, "+821012345678", BODY, "비밀 내용", CONTACT, "hong_gd")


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


def inquiry_settings(
    *, limit: Mapping[str, object] | None = None, **section: object
) -> dict[str, Any]:
    """`override_settings(SANDCORP_KIT=…)` 에 넘길 값 — `INQUIRY` 절을 바꾼다. `limit` 을 주면
    `LIMIT` 절을 통째로 바꾼다(시험 설정의 `ALLOW_ATOMIC`·큰 `MAX` 도 — 필요하면 다시 적는다)."""
    kit: dict[str, Any] = dict(settings.SANDCORP_KIT)  # Any: 설정 JSON 모양
    merged: dict[str, Any] = {**kit.get("INQUIRY", {}), **section}
    if limit is not None:
        merged["LIMIT"] = dict(limit)
    return {**kit, "INQUIRY": merged}


def received(submission: Submission, *, ip: str, principal: Principal | None = None) -> Inquiry:
    """`submit` 이 접수를 돌려줘야 하는 시험 — honeypot 이 아니면 None 이 아니다."""
    made = submit(submission, ip=ip, principal=principal)
    assert made is not None
    return made


# --- 키 묶음(봉인 키를 잃고 되찾는 시험) ---
K1, K2, INDEX = crypto.new_key(), crypto.new_key(), crypto.new_key()


@contextmanager
def ring(operating: str, recovery: str = "") -> Iterator[None]:
    conf = {"KEYS": operating, "RECOVERY_KEYS": recovery, "INDEX_KEY": f"i1:{INDEX}"}
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "CRYPTO": conf}):
        yield


def lost_k1() -> AbstractContextManager[None]:
    """운영 묶음에서 k1 을 뺀 상태 — k2 만 있다."""
    return ring(f"k2:{K2}")


def recovered() -> AbstractContextManager[None]:
    return ring(f"k2:{K2}", f"k1:{K1}")


def sealed_with_k1() -> AbstractContextManager[None]:
    return ring(f"k1:{K1}")


def store(tenant: Tenant) -> str:
    """k1 으로 봉인한 문의 한 건(`kind` 는 평문 열)."""
    with sealed_with_k1(), with_tenant(tenant):
        row = Inquiry.objects.create(
            name=NAME,
            email=EMAIL,
            phone=PHONE,
            body=BODY,
            kind="general",
            received_at=datetime(2026, 12, 5, 9, 0, tzinfo=UTC),
        )
    return row.pk
