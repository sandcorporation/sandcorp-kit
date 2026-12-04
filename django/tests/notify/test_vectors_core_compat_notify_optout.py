"""수신 거부 대조 호환 벡터(`spec/vectors/core/compat/notify-optout/match.json`) — M0.2 ⑥.

`OptOut` 을 `core.phone` 으로 옮기기 전, 광고 발송(sms·lms·email)과 알림톡 대체 발송이 수신 거부를
어떻게 대조하는지 찍었다. 옮긴 뒤 달라지는 사례는 `after`·`change`(⑥ 「옮기기」·C6)를 함께 적는다.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.test import override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify import delivery, service
from sandcorp_kit.notify.models import Message, OptOut, Template
from tests.vectors import cases, load

VECTOR = load("core/compat/notify-optout/match.json")
START = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)  # 10:00 KST
SETTINGS: dict[str, Any] = {  # Any: 설정 덩어리(JSON)
    "TENANCY": "multi",
    "NOTIFY": {"SENDER": "0200000000", "AD_OPT_OUT": "무료거부 0800000000"},
}
LONG = "#{name} 님, " + "이번 달 할인 안내입니다. " * 8  # LMS(90바이트 넘음)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clock() -> Iterator[None]:
    with use_clock(FixedClock(START)):
        yield


def _templates() -> None:
    Template(key="ad", channel="sms", body="#{name} 님, 할인", purpose="ad").save()
    Template(key="ad_long", channel="sms", body=LONG, purpose="ad").save()
    Template(key="ad_mail", channel="email", subject="할인", body="#{name} 님", purpose="ad").save()
    Template(
        key="talk",
        channel="alimtalk",
        body="#{name} 님, 수업 안내",
        kakao_template_code="KA01TP0001",
        kakao_status="approved",
        fallback_template="#{name} 님, 할인",
    ).save()


def _step(step: dict[str, str]) -> str:
    if "fallback" in step:
        # 광고성 알림톡은 저장할 수 없다 — 그 규칙 전에 만든 옛 템플릿을 흉내 낸다.
        original = service.send("talk", to=step["fallback"], vars={"name": "가상"})
        Template.objects.filter(key="talk").update(purpose="ad")
        made = delivery.fall_back(Message.objects.get(pk=original.pk))
        Template.objects.filter(key="talk").update(purpose="info")
        return "fallback" if made is not None else "no_fallback"
    message = service.send(step["template"], to=step["to"], vars={"name": "가상"}, consent=True)
    return f"ok:{message.pk}"


def observe(case: dict[str, Any]) -> dict[str, object]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    notify = {**SETTINGS["NOTIFY"], **case.get("notify", {})}
    results: list[str] = []
    with override_settings(SANDCORP_KIT={**SETTINGS, "NOTIFY": notify}), with_tenant(tenant):
        _templates()
        for recipient in case.get("opt_out", []):
            OptOut.objects.create(recipient=recipient)
        for step in case["sends"]:
            try:
                results.append(_step(step))
            except KitError as error:
                results.append(error.code)
        rows = list(Message.objects.order_by("pk").values_list("pk", "channel", "recipient"))
        stored = sorted(OptOut.objects.values_list("recipient", flat=True))
    first = {pk: n for n, (pk, _, _) in enumerate(rows, 1)}
    return {
        "results": [f"row{first[int(r[3:])]}" if r.startswith("ok:") else r for r in results],
        "rows": [[channel, recipient] for _, channel, recipient in rows],
        "opt_out": stored,
    }


def _expected(case: dict[str, Any]) -> object:
    if "after" in case:
        assert case.get("change"), f"{case['name']}: 바뀐 결과에는 명세 근거(change)가 있어야 한다"
        return case["after"]
    return case["expect"]


@pytest.mark.parametrize("case", cases(VECTOR, {"sends", "opt_out", "notify", "after", "change"}))
def test_opt_out_match(case: dict[str, Any]) -> None:
    assert observe(case) == _expected(case)
