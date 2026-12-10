"""메일함 시험 픽스처 — 테넌트 둘, 가짜 공급자, 멈춘 시계."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

import pytest
from django.test import Client

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.outbound import use_network
from sandcorp_kit.mailbox.testing import FakeProviders
from sandcorp_kit.perm.models import Role
from tests.mailbox.flow import (
    ADELE,
    BOB,
    GINA,
    HANA,
    RECORDED,
    callback,
    connect,
    extend_start,
    outcome,
)
from tests.people import login, member


@dataclass
class Sites:
    hanbit: Tenant
    dasom: Tenant

    def staff(self, *scopes: str, tenant: Tenant | None = None, name: str = "kim") -> Client:
        """그 스코프만 가진 직원 세션(역할 키는 이름·스코프로 정한다)."""
        site = tenant or self.hanbit
        key = f"mbx_{name}_{site.slug}"
        Role.objects.create(tenant=site, key=key, name=key, scopes=sorted(scopes))
        return login(member(site, f"{name}_{site.slug}", key))


@pytest.fixture
def sites(db: None) -> Sites:
    return Sites(
        Tenant.objects.create(slug="hanbit", name="한빛"),
        Tenant.objects.create(slug="dasom", name="다솜"),
    )


@pytest.fixture
def in_hanbit(sites: Sites) -> Iterator[Sites]:
    with with_tenant(sites.hanbit):
        yield sites


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    fixed = FixedClock()
    with use_clock(fixed):
        yield fixed


@pytest.fixture
def fakes(clock: FixedClock) -> Iterator[FakeProviders]:
    providers = FakeProviders(RECORDED, {"adele": ADELE, "bob": BOB, "gina": GINA, "hana": HANA})
    with use_network(providers.network):
        yield providers


INBOX = "AAMkAGI2TG93AAA="
SENT = "AAMkAGI2TG93BBB="


@dataclass
class Mailbox:
    sites: Sites
    fakes: FakeProviders
    clock: FixedClock
    line_id: str

    def line(self) -> MailConnection:
        return MailConnection.objects.get(pk=self.line_id)

    def mail(self, name: str, at: datetime, folder: str = INBOX, **extra: object) -> str:
        return self.fakes.put_mail(
            "adele",
            folder,
            message_id=f"<{name}@example.com>",
            received_at=at,
            **extra,  # type: ignore[arg-type]
        )

    def cursors(self) -> dict[str, dict[str, str]]:
        cursors: dict[str, dict[str, str]] = MailConnection._base_manager.get().cursors
        return cursors


@pytest.fixture
def box(sites: Sites, fakes: FakeProviders, clock: FixedClock) -> Iterator[Mailbox]:
    """`Mail.Read` 까지 받은 Microsoft 줄 — 폴더 둘, 테넌트 문맥 안."""
    manager = sites.staff("mailbox.manage")
    connect(manager, fakes)
    line = MailConnection._base_manager.get()
    url = extend_start(manager, line.pk).json()["authorize_url"]
    assert outcome(callback(manager, fakes.authorize(url, account="adele"))["Location"]) == {
        "mailbox": "connected",
        "intent": "extend",
        "connection": str(line.pk),
    }
    fakes.put_folder("adele", INBOX, "Inbox", kind="inbox")
    fakes.put_folder("adele", SENT, "Sent Items", kind="sentitems")
    with with_tenant(sites.hanbit):
        yield Mailbox(sites, fakes, clock, line.pk)
