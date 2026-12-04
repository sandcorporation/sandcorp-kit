"""알림 받는이 번호 호환 벡터(`spec/vectors/core/compat/notify-phone/send.json`) — M0.2 ⑥.

`core.phone` 으로 옮기기 전 `notify.send` 가 남기는 행(받는이·멱등 키)과 거부를 찍었다. 옮긴 뒤
달라지는 사례는 `after`·`change`(⑥ 입구 표)를 함께 적는다.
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
from sandcorp_kit.notify import service
from sandcorp_kit.notify.models import Message, OptOut, Template
from tests.vectors import load

VECTOR = load("core/compat/notify-phone/send.json")
START = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)  # 10:00 KST
SETTINGS: dict[str, Any] = {  # Any: 설정 덩어리(JSON)
    "TENANCY": "multi",
    "NOTIFY": {"SENDER": "0200000000", "AD_OPT_OUT": "무료거부 0800000000"},
}

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clock() -> Iterator[None]:
    with use_clock(FixedClock(START)):
        yield


def _params(items: list[dict[str, Any]]) -> list[Any]:  # Any: pytest.param
    return [pytest.param(item, id=item["name"]) for item in items]


def _templates() -> None:
    Template(key="info", channel="sms", body="#{name} 님, 수업 안내").save()
    Template(key="ad", channel="sms", body="#{name} 님, 할인", purpose="ad").save()
    Template(key="mail", channel="email", subject="안내", body="#{name} 님, 수업 안내").save()
    Template(
        key="talk",
        channel="alimtalk",
        body="#{name} 님, 수업 안내",
        kakao_template_code="KA01TP0001",
        kakao_status="approved",
        fallback_template="#{name} 님, 수업",
    ).save()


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
                message = service.send(
                    step.get("template", "info"),
                    to=step["to"],
                    vars={"name": "가상"},
                    idempotency_key=step.get("key"),
                    consent=True,
                )
                results.append(f"ok:{message.pk}")
            except KitError as error:
                results.append(error.code)
        rows = list(
            Message.objects.order_by("pk").values_list("pk", "recipient", "idempotency_key")
        )
    first = {pk: n for n, (pk, _, _) in enumerate(rows, 1)}
    return {
        "results": [f"row{first[int(r[3:])]}" if r.startswith("ok:") else r for r in results],
        "rows": [[recipient, key] for _, recipient, key in rows],
    }


def _expected(case: dict[str, Any]) -> object:
    if "after" in case:
        assert case.get("change"), f"{case['name']}: 바뀐 결과에는 명세 근거(change)가 있어야 한다"
        return case["after"]
    return case["expect"]


@pytest.mark.parametrize("case", _params(VECTOR["cases"]))
def test_send_recipient(case: dict[str, Any]) -> None:
    assert observe(case) == _expected(case)
