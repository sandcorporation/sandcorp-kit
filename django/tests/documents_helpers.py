"""문서 시험 도우미 — 테넌트·주체·가짜 렌더러 자식(`documents_echo_child.py`)·이미지 파일."""

from __future__ import annotations

import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents import render
from sandcorp_kit.documents.models import Document
from sandcorp_kit.storage import service as storage
from sandcorp_kit.storage.models import StoredFile
from sandcorp_kit.storage.policy import PURPOSES, Purpose
from tests.payments_helpers import principal

ECHO = Path(__file__).with_name("documents_echo_child.py")
ECHO_COMMAND = [sys.executable, "-I", str(ECHO)]
FAILING_COMMAND = [sys.executable, "-I", "-c", "import sys; sys.exit(3)"]

ISSUE = ("documents.issue", "documents.read")
ALL = (*ISSUE, "documents.void")
# 1×1 투명 PNG
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)

LOGOS = Purpose(
    "logos",
    max_size=1024 * 1024,
    content_types=frozenset({"image/png", "image/jpeg", "application/pdf"}),
    write_scope="documents.issue",
    read_scope="documents.read",
)

QUOTE = {
    "customer": "한빛 학원",
    "issuer": "샌드코프",
    "lines": [
        {"name": "겨울 특강", "qty": 3, "unit_price": 15000},
        {"name": "교재", "qty": 2, "unit_price": 8500},
    ],
}


SETTLEMENT = {
    "period": "2026-11",
    "issuer": "샌드코프",
    "lines": [
        {"target": "한빛 학원", "payment_count": 12, "gross": 480000, "refunded": 30000,
         "fee": 14850, "payout": 435150},
    ],
}  # fmt: skip


@dataclass
class Books:
    hanbit: Tenant
    dasom: Tenant
    clock: FixedClock

    def who(self, *scopes: str, tenant: Tenant | None = None, user: str = "u1") -> Principal:
        return principal(tenant or self.hanbit, *(scopes or ALL), user=user)

    def logo(self, *, tenant: Tenant | None = None, content_type: str = "image/png") -> StoredFile:
        """그 테넌트가 올린 이미지 파일(ready)."""
        who = tenant or self.hanbit
        data = PNG if content_type == "image/png" else b"%PDF-1.4\n"
        with with_tenant(who):
            return storage.put_bytes(
                self.who(tenant=who), "logos", name="logo.png", data=data, content_type=content_type
            )

    def issue(self, key: str = "k1", *, tenant: Tenant | None = None) -> Document:
        """견적서 하나를 발행해 돌려준다(가짜 렌더러)."""
        from sandcorp_kit.documents import service

        who = tenant or self.hanbit
        with with_tenant(who):
            return service.issue(self.who(tenant=who), "quote", QUOTE, key=key)

    def docs(self, tenant: Tenant | None = None) -> list[Document]:
        with with_tenant(tenant or self.hanbit):
            return list(Document.objects.order_by("created_at", "pk"))


def open_books(stack: ExitStack) -> Books:
    """두 학원·멈춘 시계(2026-12-02 KST)·가짜 렌더러·이미지 purpose. `stack` 이 닫을 때 되돌린다."""
    from datetime import UTC, datetime

    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    clock = FixedClock(datetime(2026, 12, 2, 3, 0, tzinfo=UTC))
    stack.enter_context(use_clock(clock))
    stack.enter_context(render.use_command(ECHO_COMMAND))
    for_this_test(PURPOSES.override({"logos": LOGOS}))
    return Books(hanbit, dasom, clock)
