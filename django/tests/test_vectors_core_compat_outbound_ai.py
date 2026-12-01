"""`spec/vectors/core/compat/outbound/ai.json` 실행기 — AI 제공자 바깥 호출 호환 벡터."""

import json
from collections.abc import Iterator, Mapping

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.ai import budget, prompts, service
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import (
    AnthropicProvider,
    HttpResponse,
    OpenAIProvider,
    Usage,
    use_provider,
)
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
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
    "PRICES": {
        "anthropic:claude-example": {"input": 3, "output": 15, "cached": 0.3},
        "openai:gpt-example": {"input": 2, "output": 8, "cached": 0.5},
    },
    "KRW_PER_USD": 1400,
    "MONTHLY_LIMIT_KRW": 100,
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
    kit: dict[str, object] = {**settings.SANDCORP_KIT, "AI": {**AI, "PROVIDERS": providers}}
    if "allow" in case:
        kit["OUTBOUND"] = {"ALLOW": case["allow"]}
    return kit


@pytest.fixture
def tenant() -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


class Calls:
    def __init__(self, replies: Mapping[str, Mapping[str, object]]) -> None:
        self.replies = replies
        self.count = 0

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse:
        default = {
            ANTHROPIC: {"recorded": "anthropic/messages.json"},
            OPENAI: {"recorded": "openai/chat-completions.json"},
        }
        spec = self.replies.get(url) or default.get(url) or {"recorded": "anthropic/messages.json"}
        if spec.get("fail") == "connect":
            raise ConnectionError("연결 거부")
        self.count += 1
        if spec.get("fail") == "body":
            raise TimeoutError("응답 머리 뒤 끊김")
        status, data = answer(spec)
        return HttpResponse(status, data)


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_ai_compat(case: Case, tenant: Tenant) -> None:
    prompts.default_prompt("remote.summary", template="{{ x }}", params={"max_tokens": 50})
    calls = Calls(case.get("replies", {}))
    with (
        override_settings(SANDCORP_KIT=settings_for(case)),
        use_provider("anthropic", AnthropicProvider(calls)),
        use_provider("openai", OpenAIProvider(calls)),
    ):
        run = service.run(WHO, "remote.summary", variables={"x": "hi"})
        try:
            service.raise_for(run)
            status = 200
        except KitError as error:
            status = error.status
        check(case["expect"], status, calls.count)


def check(expect: Mapping[str, object], status: int, calls: int) -> None:
    rows = list(AiRun.objects.order_by("provider"))  # 경로 차례 = 이름 차례
    want = expect["runs"]
    assert isinstance(want, list)
    assert [(r.provider, r.status) for r in rows] == [(w["provider"], w["status"]) for w in want]
    for row, wanted in zip(rows, want, strict=True):
        if wanted["charged"] == "ceiling":
            assert row.cost_krw == row.reserved_krw
        else:  # 받은 usage 로 셈한 값
            used = Usage(row.usage["in"], row.usage["out"], row.usage["cached"])
            price = budget.price(budget.Target(row.provider, row.model))
            assert row.cost_krw == budget.cost(price, used, budget.krw_per_usd())
        if "error_code" in wanted:
            assert getattr(row, "error_code", None) == wanted["error_code"]
    assert (status, calls) == (expect["http"], expect["calls"])
