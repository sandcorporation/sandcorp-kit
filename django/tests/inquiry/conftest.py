"""문의함 시험 픽스처 — 테넌트 둘."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import LazySettings

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify import slots
from sandcorp_kit.notify.fake import FakeChannel
from sandcorp_kit.notify.models import Template
from tests.inquiry_helpers import Sites, inquiry_settings


@pytest.fixture
def sites(db: None) -> Sites:
    """테넌트 둘(문맥은 열지 않는다 — HTTP 시험은 요청이 문맥을 정한다)."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    return Sites(hanbit, Tenant.objects.create(slug="dasom", name="다솜"))


@pytest.fixture
def in_hanbit(sites: Sites) -> Iterator[Sites]:
    """서비스 시험 — 한빛 문맥 안."""
    with with_tenant(sites.hanbit):
        yield sites


# 여러 번 접수하는 시험이 한도에 걸리지 않게 크게 둔다(한도 시험은 `inquiry_settings(limit=…)`).
QUIET: dict[str, object] = {"ALLOW_ATOMIC": True, "MAX": 10_000}


@pytest.fixture(autouse=True)
def _allow_atomic(settings: LazySettings) -> None:
    """시험은 TestCase 의 바깥 `atomic` 안에서 돈다 — 시험 설정에서만 접수 한도 거부를 푼다.
    감지·롤백 시험(`transaction=True`)은 `strict_atomic` 으로 되돌려 돈다."""
    kit: dict[str, Any] = dict(settings.SANDCORP_KIT)
    demo: dict[str, Any] = dict(
        kit.get("INQUIRY", {})
    )  # 데모가 켠 알림·답장 템플릿은 시험마다 스스로 켠다
    for key in ("REPLY_TEMPLATE", "NOTIFY"):
        demo.pop(key, None)
    settings.SANDCORP_KIT = {**kit, "INQUIRY": demo}
    settings.SANDCORP_KIT = inquiry_settings(limit=QUIET)


REPLY_TEMPLATE = "inquiry_reply"
ALERT_TEMPLATE = "inquiry_alert"
STAFF_TO = ("desk@school.test", "boss@school.test")


def install_templates(sites: Sites) -> None:
    """두 테넌트에 답장·알림 템플릿(이메일 채널)을 둔다."""
    for tenant in (sites.hanbit, sites.dasom):
        with with_tenant(tenant):
            Template(
                key=REPLY_TEMPLATE, channel="email", subject="문의 답장 #{id}", body="#{body}"
            ).save()
            Template(
                key=ALERT_TEMPLATE,
                channel="email",
                subject="새 문의(#{kind})",
                body="문의 #{id} 가 #{received_at} 에 접수됐다 #{url}",
            ).save()


@pytest.fixture
def mail(settings: LazySettings, sites: Sites) -> Iterator[FakeChannel]:
    """답장 템플릿을 켜고 이메일 채널을 fake 로 바꾼다 — 보낸 것은 `mail.sent`."""
    settings.SANDCORP_KIT = inquiry_settings(limit=QUIET, REPLY_TEMPLATE=REPLY_TEMPLATE)
    install_templates(sites)
    channel = FakeChannel()
    with slots.channel.override({"email": channel}):
        yield channel
