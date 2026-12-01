"""데모: 학부모가 전화로 수신 거부를 알리면 학원 광고가 어떤 채널·모양으로도 가지 않는다(M0.2 ⑥)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from booking.models import Student
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify import service
from sandcorp_kit.notify.models import Message, OptOut, Template

NOW = datetime(2026, 3, 2, 2, 0, tzinfo=UTC)  # 11:00 KST
_BASE: dict[str, Any] = settings.SANDCORP_KIT  # Any: 설정 덩어리(JSON)
KIT = {**_BASE, "NOTIFY": {**_BASE.get("NOTIFY", {}), "AD_OPT_OUT": "무료거부 0800000000"}}


@pytest.mark.django_db
def test_parent_opt_out_by_phone_blocks_ads_in_every_shape() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    with use_clock(FixedClock(NOW)), override_settings(SANDCORP_KIT=KIT), with_tenant(hanbit):
        Template(key="spring_sale", channel="sms", body="봄 학기 할인", purpose="ad").save()
        Template(
            key="spring_sale_long",
            channel="sms",
            body="봄 학기 수강료를 할인합니다. 자세한 내용은 학원으로 문의해 주세요. " * 2,
            purpose="ad",
        ).save()
        student = Student.objects.create(name="가상 학생 김", phone="01000001234")
        # 상담 직원이 통화 중 들은 대로 적는다 — 하이픈 모양.
        service.opt_out("010-0000-1234")
        # 학생 칸에 저장된 모양·국제 모양 어느 쪽으로 보내도 막힌다.
        for to in (student.phone, "+82 10-0000-1234"):
            for template in ("spring_sale", "spring_sale_long"):
                with pytest.raises(InvalidArgs) as caught:
                    service.send(template, to=to, consent=True)
                assert caught.value.fields == {"to": ["opted_out"]}
        assert Message.objects.count() == 0
        assert list(OptOut.objects.values_list("recipient", flat=True)) == ["+821000001234"]
        # 다른 학부모에게는 간다.
        sent = service.send("spring_sale", to="010-0000-5678", consent=True)
        assert sent.recipient == "+821000005678"
