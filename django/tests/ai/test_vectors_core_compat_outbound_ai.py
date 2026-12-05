"""`spec/vectors/core/compat/outbound/ai.json` 실행기 — AI 제공자 바깥 호출 호환 벡터."""

import json
from collections.abc import Iterator, Mapping
from decimal import Decimal
from typing import Any, cast

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.ai import budget, prompts, service
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import (
    AnthropicProvider,
    OpenAIProvider,
    Usage,
)
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage.models import UsageReservation
from tests.fake_http import PUBLIC_IP
from tests.vectors import VECTORS, Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("core/compat/outbound/ai.json")
KEYS = {"replies", "dns", "providers", "allow", "was"}
RECORDED = VECTORS / "ai" / "recorded"
WHO = Principal(iss="kit", sub="u1", kind="user", via="web", user_id="1")
ANTHROPIC = "https://api.anthropic.com/v1/messages"
OPENAI = "https://api.openai.com/v1/chat/completions"
AI = {
    "ROUTES": {"remote.summary": ["anthropic:claude-example", "openai:gpt-example"]},
}
PRICES = {
    "anthropic:claude-example": {"input": 3, "output": 15, "cached": 0.3},
    "openai:gpt-example": {"input": 2, "output": 8, "cached": 0.5},
}


def recorded(name: str) -> dict[str, object]:
    data: dict[str, object] = json.loads((RECORDED / name).read_text())
    return data


def answer(spec: Mapping[str, object]) -> tuple[int, bytes]:
    """`replies` 한 칸 → (상태, 본문)."""
    if "recorded" in spec:
        data = recorded(str(spec["recorded"]))
        return int(str(data["status"])), json.dumps(data["body"]).encode()
    status = int(str(spec.get("status", 200)))
    if "text" in spec:
        return status, str(spec["text"]).encode()
    return status, json.dumps(spec.get("json")).encode()


def settings_for(case: Case) -> dict[str, object]:
    providers: dict[str, dict[str, str]] = {
        "anthropic": {"API_KEY": "k-anthropic"},
        "openai": {"API_KEY": "k-openai"},
    }
    for name, extra in case.get("providers", {}).items():
        providers[name] = {**providers[name], **extra}
    kit: dict[str, object] = {
        **settings.SANDCORP_KIT,
        "AI": AI,
        "USAGE": {**cast(dict[str, Any], settings.SANDCORP_KIT["USAGE"]), "PRICES": PRICES},
        "ADAPTERS": accounts("ai.provider", providers),
    }
    if "allow" in case:
        kit["OUTBOUND"] = {"ALLOW": case["allow"]}
    return kit


@pytest.fixture
def tenant() -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


DEFAULTS: dict[str, Mapping[str, object]] = {
    ANTHROPIC: {"recorded": "anthropic/messages.json"},
    OPENAI: {"recorded": "openai/chat-completions.json"},
}


def network_for(case: Case) -> FakeNetwork:
    """`replies` 를 주소별 고정본으로. 이름은 `dns` 가 없으면 공인 주소로 푼다."""
    net = FakeNetwork({"api.anthropic.com": [PUBLIC_IP], "api.openai.com": [PUBLIC_IP]})
    for host, addresses in case.get("dns", {}).items():
        net.answers(host, addresses)
    for url, spec in {**DEFAULTS, **case.get("replies", {})}.items():
        status, body = answer(spec)
        headers = spec.get("headers", {})
        assert isinstance(headers, dict)
        fail = spec.get("fail")
        net.reply(url, status=status, headers=headers, body=body, fail=fail)
    return net


def serving[P: (AnthropicProvider, OpenAIProvider)](cls: type[P], net: FakeNetwork) -> P:
    provider = llm_provider.resolve(cls.name)  # 설정의 계정으로 — 전송기만 가짜 네트워크
    assert isinstance(provider, cls)
    provider.transport = cls.transmitter(provider.options, network=net.network)
    return provider


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_ai_compat(case: Case, tenant: Tenant) -> None:
    prompts.default_prompt("remote.summary", template="{{ x }}", params={"max_tokens": 50})
    net = network_for(case)
    with override_settings(SANDCORP_KIT=settings_for(case)):
        with (
            llm_provider.override({"anthropic": serving(AnthropicProvider, net)}),
            llm_provider.override({"openai": serving(OpenAIProvider, net)}),
        ):
            run = service.run(WHO, "remote.summary", variables={"x": "hi"})
        try:
            service.raise_for(run)
            status = 200
        except KitError as error:
            status = error.status
        check(case["expect"], status, len(net.calls))


def check(expect: Mapping[str, object], status: int, calls: int) -> None:
    rows = list(AiRun.objects.order_by("provider"))  # 경로 차례 = 이름 차례
    want = expect["runs"]
    assert isinstance(want, list)
    assert [(r.provider, r.status) for r in rows] == [(w["provider"], w["status"]) for w in want]
    for row, wanted in zip(rows, want, strict=True):
        if wanted["charged"] == "ceiling":  # 응답을 잃어 예약액으로 확정
            reserved = UsageReservation.objects.get(pk=str(row.usage_reservation_id))
            assert row.cost_usd == Decimal(reserved.amounts["cost_usd"]) > 0
        elif wanted["charged"] == "released":  # 요청이 나가지 않아 예약을 전액 돌려줬다
            assert row.cost_usd == 0
            held = UsageReservation.objects.get(pk=str(row.usage_reservation_id))
            assert held.status == "released"
        else:  # 받은 usage 로 셈한 값
            used = Usage(row.usage["in"], row.usage["out"], row.usage["cached"])
            price = budget.price(budget.Target(row.provider, row.model))
            assert row.cost_usd == budget.cost(price, used)
        if "error_code" in wanted:
            assert row.error_code == wanted["error_code"]
    assert (status, calls) == (expect["http"], expect["calls"])
