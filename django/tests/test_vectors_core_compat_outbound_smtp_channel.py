"""`spec/vectors/core/compat/outbound/smtp-channel.json` 실행기 — notify smtp 채널 SMTP ①."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.test import override_settings

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify import service
from sandcorp_kit.notify.channels import SmtpChannel, use_channels
from sandcorp_kit.notify.models import Template
from tests.smtp import scripted_smtp
from tests.vectors import Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("core/compat/outbound/smtp-channel.json")
KEYS = {"fail", "was"}


@pytest.fixture(autouse=True)
def _world() -> Iterator[Tenant]:
    with (
        override_settings(SANDCORP_KIT={"TENANCY": "multi"}),
        use_clock(FixedClock(datetime(2026, 3, 2, 1, 0, tzinfo=UTC))),
    ):
        tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        with with_tenant(tenant):
            Template(key="hello", channel="email", subject="#{name} 님", body="안녕 #{name}").save()
            yield tenant


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_smtp_channel_compat(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    fail = case.get("fail", {})
    message = service.send("hello", to="a@academy.test", vars={"name": "가상"})
    with (
        scripted_smtp(
            monkeypatch, at=fail.get("at"), error=fail.get("error", ""), timeout=10
        ) as server,
        use_channels({"email": SmtpChannel()}),
    ):
        tally = worker.run_once("w")
    message.refresh_from_db()
    expect = case["expect"]
    assert getattr(tally, expect["tally"]) == 1
    assert message.status == expect["message"]
    assert len(server.mails) == expect["mails"]
