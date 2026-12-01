"""`spec/vectors/core/compat/outbound/solapi.json` 실행기 — 솔라피 바깥 호출 호환 벡터."""

import json
import urllib.parse
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime

import pytest
from django.test import override_settings

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError, Transient
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify import service
from sandcorp_kit.notify.channels import use_channels
from sandcorp_kit.notify.models import Template
from sandcorp_kit.notify.solapi import HttpResponse, SolapiChannel
from tests.vectors import VECTORS, Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("core/compat/outbound/solapi.json")
KEYS = {"op", "replies", "dns", "was"}
RECORDED = VECTORS / "notify" / "recorded" / "solapi"
PROVIDER_ID = "M4V20260302090000ABCDEFGHIJKLMNO"
NOTIFY = {
    "TENANCY": "multi",
    "NOTIFY": {
        "SENDER": "0200000000",
        "SOLAPI": {"API_KEY": "k", "API_SECRET": "s", "PF_ID": "PF01"},
    },
}
DEFAULTS = {
    "/messages/v4/send-many/detail": {"recorded": "send-many-detail.json"},
    "/messages/v4/list": {"recorded": "list.json"},
}


def body_of(spec: Mapping[str, object]) -> bytes:
    if "recorded" in spec:
        return (RECORDED / str(spec["recorded"])).read_bytes()
    if "text" in spec:
        return str(spec["text"]).encode()
    return json.dumps(spec.get("json")).encode()


@pytest.fixture(autouse=True)
def _world() -> Iterator[Tenant]:
    with (
        override_settings(SANDCORP_KIT=NOTIFY),
        use_clock(FixedClock(datetime(2026, 3, 2, 1, 0, tzinfo=UTC))),
    ):
        tenant = Tenant.objects.create(slug="hanbit", name="한빛")
        with with_tenant(tenant):
            Template(key="text", channel="sms", body="#{body}").save()
            yield tenant


class Calls:
    def __init__(self, replies: Mapping[str, Mapping[str, object]]) -> None:
        self.replies = {**DEFAULTS, **replies}
        self.count = 0

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse:
        spec = self.replies[urllib.parse.urlsplit(url).path]
        if spec.get("fail") == "connect":
            raise ConnectionError("연결 거부")
        self.count += 1
        if spec.get("fail") == "body":
            raise TimeoutError("응답 머리 뒤 끊김")
        return HttpResponse(int(str(spec.get("status", 200))), body_of(spec))


def status_of(channel: SolapiChannel) -> str:
    try:
        return str(channel.status(PROVIDER_ID))
    except Transient:
        return "transient"
    except KitConfigError:
        return "config"


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_solapi_compat(case: Case) -> None:
    calls = Calls(case.get("replies", {}))
    channel = SolapiChannel(calls)
    expect = case["expect"]
    if case["op"] == "status":
        assert (status_of(channel), calls.count) == (expect["result"], expect["calls"])
        return
    message = service.send("text", to="01000000001", vars={"body": "안녕"})
    with use_channels({"sms": channel}):
        tally = worker.run_once("w")
    message.refresh_from_db()
    assert getattr(tally, expect["tally"]) == 1
    assert (message.status, calls.count) == (expect["message"], expect["calls"])
