"""K18 AI 실행 — 용도 경로·프롬프트 판·예약/정산·월 한도·대체 모델·정산 워커·제공자 고정본."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from sandcorp_kit.ai import budget, prompts, service
from sandcorp_kit.ai.models import AiRun, PromptVersion
from sandcorp_kit.ai.providers import (
    JSON,
    AnthropicProvider,
    FakeProvider,
    LlmRequest,
    LlmResponse,
    Message,
    OpenAIProvider,
    ProviderError,
    Usage,
)
from sandcorp_kit.ai.signals import run_completed
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core import events
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Transient
from sandcorp_kit.core.ext import AccountRef, SlotMisconfigured
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.jobs.registry import get as registered
from sandcorp_kit.usage import service as usage_service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter, UsageReservation
from tests import event_compat
from tests.fake_http import Answer, FakeHttp, Step
from tests.migration_helpers import restore, rollback

RECORDED = Path(__file__).resolve().parents[3] / "spec" / "vectors" / "ai" / "recorded"
START = datetime(2026, 3, 10, 1, 0, tzinfo=UTC)
WHO = Principal(iss="kit", sub="u1", kind="user", via="web", user_id="1")
AI = {
    "ROUTES": {
        "test.summary": ["fake:main", "fake:backup"],
        "test": ["fake:main"],
        "remote.summary": ["anthropic:claude-example", "openai:gpt-example"],
    },
}
# 단가표(USD / 100만 토큰)와 월 한도(규칙 `ai.monthly.cost`, 마이크로달러)는 사용량 모듈 설정.
PRICES = {
    "fake:main": {"input": 3, "output": 15, "cached": 0.3},
    "fake:backup": {"input": 1, "output": 5},
    "anthropic:claude-example": {"input": 3, "output": 15, "cached": 0.3},
    "openai:gpt-example": {"input": 2, "output": 8, "cached": 0.5},
}
LIMIT = 100_000  # USD 0.1 — 한 호출의 예약액(약 USD 0.003)이 여러 번 들어간다
RULE = "ai.monthly.cost"

prompts.default_prompt(
    "test.summary",
    system="세 줄 요약",
    template="{{ date }} 예약 {{ total }}건",
    params={"max_tokens": 200},
)


def ai(limit: int = LIMIT, **changes: object) -> dict[str, object]:
    """AI 설정을 바꾼 `SANDCORP_KIT` — `limit` 은 월 한도(마이크로달러), `PROVIDERS={이름: 옵션}` 은
    Slot 계정(`ADAPTERS`)으로."""
    providers = changes.pop("PROVIDERS", None)
    usage = {
        **cast(dict[str, object], settings.SANDCORP_KIT["USAGE"]),
        "PRICES": PRICES,
        "RULES": [{"key": RULE, "limit": limit}],
    }
    kit: dict[str, object] = {**settings.SANDCORP_KIT, "AI": {**AI, **changes}, "USAGE": usage}
    if isinstance(providers, dict):
        kit["ADAPTERS"] = accounts("ai.provider", providers)
    return kit


@pytest.fixture(autouse=True)
def _settings() -> Iterator[None]:
    with override_settings(SANDCORP_KIT=ai()):
        yield


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    value = FakeProvider()
    with llm_provider.override({"fake": value}):
        yield value


def _run(**variables: object) -> AiRun:
    return service.run(
        WHO,
        "test.summary",
        variables={"date": "2026-03-10", "total": 3, **variables},
        input_ref="dashboard:2026-03-10",
    )


def _counter(month: str = "2026-03") -> UsageCounter:
    """테넌트 월 비용 카운터(`used`·`reserved` 는 마이크로달러)."""
    return UsageCounter.objects.get(rule_key=RULE, scope_key="-", window_key=month)


def _micro(amount: Decimal) -> int:
    return int(amount * 1_000_000)


def test_run_records_version_usage_cost(
    tenant: Tenant, clock: FixedClock, fake: FakeProvider
) -> None:
    seen: list[AiRun] = []
    run_completed.connect(lambda sender, run, **_: seen.append(run), weak=False, dispatch_uid="t1")
    try:
        run = _run()
    finally:
        run_completed.disconnect(dispatch_uid="t1")
    assert run.status == "ok"
    assert run.prompt_version is not None and run.prompt_version.version == 1
    assert (run.provider, run.model) == ("fake", "main")
    assert fake.requests[0].messages[0].content == "2026-03-10 예약 3건"
    assert fake.requests[0].max_tokens == 200
    assert run.output is not None and run.output["text"] != ""
    usage = Usage(input=len("세 줄 요약2026-03-10 예약 3건"), output=len(run.output["text"]))
    assert run.usage == usage.as_json()
    assert run.cost_usd == budget.cost(budget.price(budget.Target("fake", "main")), usage) > 0
    assert run.input_text == "" and len(run.input_digest) == 64  # 기본은 해시만
    assert run.principal == "1" and run.principal_kind == "user"
    assert (_counter().reserved, _counter().used) == (0, _micro(run.cost_usd))
    assert run.usage_reservation_id is not None
    assert [r.pk for r in seen] == [run.pk]


def test_store_input_setting(tenant: Tenant, clock: FixedClock, fake: FakeProvider) -> None:
    with override_settings(SANDCORP_KIT=ai(STORE_INPUT=True)):
        assert _run().input_text == "2026-03-10 예약 3건"


def test_missing_variable_is_400(tenant: Tenant, fake: FakeProvider) -> None:
    with pytest.raises(prompts.PromptVariableMissing) as caught:
        service.run(WHO, "test.summary", variables={"date": "x"})
    assert caught.value.fields == {"total": ["required"]}
    assert fake.requests == []


def test_template_value_not_reinterpreted() -> None:
    assert prompts.render("{{ a }}/{{ b }}", {"a": "{{ b }}", "b": "x"}) == "{{ b }}/x"


def test_new_version_only_for_new_runs(
    tenant: Tenant, clock: FixedClock, fake: FakeProvider
) -> None:
    first = _run()
    published = prompts.publish(
        "test.summary", template="v2 {{ date }} {{ total }}", created_by="1"
    )
    second = _run()
    first.refresh_from_db()
    assert first.prompt_version is not None and first.prompt_version.version == 1
    assert second.prompt_version_id == published.pk and published.version == 2
    assert fake.requests[1].messages[0].content == "v2 2026-03-10 3"
    assert sorted(
        PromptVersion.objects.filter(key="test.summary").values_list("version", "active")
    ) == [(1, False), (2, True)]


def test_over_limit_calls_nothing(tenant: Tenant, clock: FixedClock, fake: FakeProvider) -> None:
    with override_settings(SANDCORP_KIT=ai(1000)):  # 예약액(약 USD 0.003)이 한도를 넘는다
        run = _run()
    assert run.status == "budget_exceeded"
    assert run.error_code == f"usage_limit:{RULE}" and run.usage_reservation_id is None
    assert fake.requests == []
    assert not UsageCounter.objects.filter(rule_key=RULE, reserved__gt=0).exists()
    with pytest.raises(service.AiBudgetExceeded) as caught:  # UsageLimitExceeded 의 하위 — 429
        service.raise_for(run)
    assert isinstance(caught.value, UsageLimitExceeded) and caught.value.status == 429
    assert caught.value.extra["ai_run"] == run.pk and caught.value.extra["rule"] == RULE
    assert caught.value.retry_after is not None and caught.value.retry_after > 0


def test_spent_counts_toward_limit(tenant: Tenant, clock: FixedClock, fake: FakeProvider) -> None:
    first = _run()  # 한 번 쓴 비용이 한도에 든다 — 한도를 그 위로 한 호출분만 남긴다
    spent = _micro(first.cost_usd)
    with override_settings(SANDCORP_KIT=ai(spent + 1)):
        assert _run().status == "budget_exceeded"
    assert len(fake.requests) == 1  # 두 번째는 호출 0


def test_fallback_once_on_provider_error(
    tenant: Tenant, clock: FixedClock, fake: FakeProvider
) -> None:
    fake.script(ProviderError("HTTP 529", answered=True, status=529))
    run = _run()
    assert run.status == "ok" and run.model == "backup"
    first = AiRun.objects.get(pk=run.fallback_from_id)
    assert (first.status, first.model, first.cost_usd) == ("error", "main", Decimal(0))
    assert len(fake.requests) == 2
    assert (_counter().reserved, _counter().used) == (0, _micro(run.cost_usd))
    # 대체 모델은 새 예약을 잡는다 — 모델마다 한 번, 서로 다른 예약
    assert first.usage_reservation_id and run.usage_reservation_id
    assert first.usage_reservation_id != run.usage_reservation_id
    models = dict(UsageReservation.objects.values_list("id", "model"))
    assert models[first.usage_reservation_id] == "fake:main"
    assert models[run.usage_reservation_id] == "fake:backup"


def test_misconfigured_fallback_leaves_no_run(
    tenant: Tenant, clock: FixedClock, fake: FakeProvider
) -> None:
    """대체 경로의 계정이 설정 오류면 첫 모델도 부르지 않는다 — 행·예약액 0."""
    routes = {"test.summary": ["fake:main", "pigeon:m"]}
    with override_settings(SANDCORP_KIT=ai(ROUTES=routes)):
        fake.script(ProviderError("HTTP 529", answered=True, status=529))
        with pytest.raises(SlotMisconfigured):
            _run()
    assert (AiRun.objects.count(), len(fake.requests)) == (0, 0)
    assert not UsageReservation.objects.exists()


def test_all_fail_charges_usage_or_ceiling(
    tenant: Tenant, clock: FixedClock, fake: FakeProvider
) -> None:
    fake.script(
        ProviderError("JSON 아님", answered=True, usage=Usage(input=10, output=5)),
        ProviderError("끊김", answered=False),
    )
    last = _run()
    first = AiRun.objects.get(pk=last.fallback_from_id)
    assert first.cost_usd == budget.cost(
        budget.price(budget.Target("fake", "main")), Usage(input=10, output=5)
    )
    # 요청이 나가지 않았으면(effect=none) 예약을 전액 돌려주고 비용 0
    assert last.status == "error" and last.cost_usd == 0
    assert (_counter().reserved, _counter().used) == (0, _micro(first.cost_usd))
    assert len(fake.requests) == 2
    with pytest.raises(service.AiUnavailable):
        service.raise_for(last)


def test_refused(tenant: Tenant, clock: FixedClock, fake: FakeProvider) -> None:
    fake.script(LlmResponse("", Usage(input=5, output=1), "main", refused=True))
    run = _run()
    assert run.status == "refused" and len(fake.requests) == 1
    with pytest.raises(service.AiRefused):
        service.raise_for(run)


def test_settles_into_reserved_month(tenant: Tenant, fake: FakeProvider) -> None:
    clock = FixedClock(datetime(2026, 3, 31, 14, 59, 59, tzinfo=UTC))  # 서울 3월 31일 23:59:59

    def slow(request: LlmRequest) -> LlmResponse:
        clock.advance(2)  # 호출 중 4월로 넘어간다
        return LlmResponse("ok", Usage(input=10, output=10), request.model)

    fake.script(slow)
    with use_clock(clock):
        run = _run()
    assert run.month == "2026-03"
    assert _counter().used == _micro(run.cost_usd) > 0
    assert not UsageCounter.objects.filter(rule_key=RULE, window_key="2026-04").exists()


def test_expired_reservation_settles_run_at_reserved_amount(
    tenant: Tenant, clock: FixedClock, fake: FakeProvider
) -> None:
    """호출 중 프로세스가 죽어 정산이 안 오면 `usage.expire` 가 예약액으로 확정하고 구독자가 `AiRun`
    을 닫는다(옛 `ai.settle_stale` 자리)."""

    def dies(request: LlmRequest) -> LlmResponse:
        raise SystemExit  # 호출 중 프로세스가 죽는다

    fake.script(dies)
    with pytest.raises(SystemExit):
        _run()
    pending = AiRun.objects.get()
    reserved = _counter().reserved
    assert pending.status == "pending" and reserved > 0
    assert pending.usage_reservation_id is not None
    assert registered("ai.settle_stale") is None  # 주기 작업은 없다
    clock.advance(14 * 60)
    assert usage_service.expire().expired == 0
    clock.advance(16 * 60)
    assert usage_service.expire().expired == 1
    pending.refresh_from_db()
    assert pending.status == "error" and pending.cost_usd * 1_000_000 == reserved
    assert pending.error.startswith("unsettled")
    assert (_counter().reserved, _counter().used) == (0, reserved)
    # 늦게 온 정산은 한 번 더 세지 않는다
    assert budget.settle(pending, Decimal(1), "ok") is False
    assert _counter().used == reserved


def test_reply_lost_charges_reserved_amount(tenant: Tenant, clock: FixedClock) -> None:
    """응답을 잃은(effect=possible) 호출은 예약액으로 확정 — 카운터 `used` 가 예약액만큼 오른다."""
    fake = FakeProvider()
    fake.script(ProviderError("끊김", answered=False, uncertain=True))
    with llm_provider.override({"fake": fake}):
        run = _run()
    assert (run.status, run.error_code) == ("error", "provider_uncertain")
    reservation = UsageReservation.objects.get(pk=str(run.usage_reservation_id))
    assert run.cost_usd == Decimal(reservation.amounts["cost_usd"]) > 0
    assert reservation.status == "settled"
    assert (_counter().reserved, _counter().used) == (0, _micro(run.cost_usd))
    assert len(fake.requests) == 1  # 대체 없이 멈춘다


def test_reserve_commits_before_call_and_is_refused_inside_atomic(
    tenant: Tenant, clock: FixedClock
) -> None:
    """호출이 나갈 때 예약은 이미 커밋돼 있다(`usage.reserve` 는 자기 트랜잭션) — 호출 안에서 바깥
    `atomic` 이 없고 `pending` 행·열린 예약이 보인다."""
    seen: list[tuple[int, int, int]] = []

    def probe(request: LlmRequest) -> LlmResponse:
        seen.append(
            (
                len(connection.atomic_blocks) - base,
                UsageReservation.objects.filter(status="open").count(),
                AiRun.objects.filter(status="pending").count(),
            )
        )
        return LlmResponse("ok", Usage(input=1, output=1), request.model)

    base = len(connection.atomic_blocks)
    fake = FakeProvider()
    fake.script(probe)
    with llm_provider.override({"fake": fake}):
        _run()
    assert seen == [(0, 1, 1)]


def test_system_check_missing_price() -> None:
    with override_settings(SANDCORP_KIT=ai(ROUTES={"x": ["fake:none", "nope:m"]})):
        ids = {m.id for m in run_checks()}
    assert {"kit_ai.E001", "kit_ai.E002"} <= ids


def test_route_missing_is_error(tenant: Tenant) -> None:
    with pytest.raises(budget.AiNotConfigured):
        budget.route("unknown")
    assert [t.key for t in budget.route("test.other")] == ["fake:main"]  # 앞 마디로 찾는다


# ── 동시 예약 — 실제 DB 잠금 ──────────────────────────────────────


@pytest.mark.skipif(connection.vendor == "sqlite", reason="행 잠금은 PostgreSQL·MySQL")
@pytest.mark.django_db(transaction=True)
def test_concurrent_reservations_never_exceed_limit() -> None:
    """열 호출이 한도 바로 아래(세 건분 + 1마이크로달러)에서 동시에 예약을 다툰다 —
    정확히 세 건만 들어가고 예약액 합이 한도를 넘지 않는다(초과 0)."""
    tenant = Tenant.objects.create(slug="race", name="경합")
    gate = threading.Barrier(10)
    lock = threading.Lock()
    holding: list[int] = []
    settled = threading.Event()  # 예약 3·거부 7 이 모두 정해졌다
    release = threading.Event()
    reserved: list[int] = []
    results: list[str] = []

    def held(request: LlmRequest) -> LlmResponse:
        with lock:
            holding.append(1)
            if len(holding) == 3 and len(results) == 7:
                settled.set()
        release.wait(5)  # 예약을 쥔 채 머문다
        return LlmResponse("x", Usage(input=1, output=1), request.model)

    fake = FakeProvider()
    fake.script(*([held] * 10))
    ceiling = budget.max_cost(
        budget.price(budget.Target("fake", "main")),
        LlmRequest("main", "세 줄 요약", [Message("user", "2026-03-10 예약 3건")], 200),
    )
    limit = _micro(ceiling) * 3 + 1  # 정확히 세 건만 들어간다

    def _retrying() -> str:
        """맨 위 호출자의 몫 — MySQL 교착·잠금 시간 초과(`Transient`)면 처음부터 다시 한다."""
        for _ in range(20):
            try:
                return _run().status
            except Transient:
                continue
        raise AssertionError("계속 Transient")

    def call() -> None:
        try:
            with with_tenant(tenant), use_clock(FixedClock(START)):
                gate.wait(5)
                status = _retrying()
                with lock:
                    results.append(status)
                    if len(holding) == 3 and len(results) == 7:
                        settled.set()
        finally:
            connection.close()

    with (
        override_settings(SANDCORP_KIT=ai(limit, ROUTES={"test.summary": ["fake:main"]})),
        llm_provider.override({"fake": fake}),
    ):
        threads = [threading.Thread(target=call) for _ in range(10)]
        for thread in threads:
            thread.start()
        assert settled.wait(5)  # 앞 호출이 정산하기 전에 모두 예약을 다퉜다
        with with_tenant(tenant):
            reserved.append(_counter().reserved)
        release.set()
        for thread in threads:
            thread.join(10)
    assert sorted(results) == ["budget_exceeded"] * 7 + ["ok"] * 3
    assert len(fake.requests) == 3
    assert reserved[0] == _micro(ceiling) * 3 <= limit
    with with_tenant(tenant):
        row = _counter()
        assert row.reserved == 0 and row.used <= limit


# ── 제공자 고정본(문서 예시 모양) 재생 ──────────────────────────────


ANTHROPIC = "https://api.anthropic.com/v1/messages"
OPENAI = "https://api.openai.com/v1/chat/completions"


def serving[P: (AnthropicProvider, OpenAIProvider)](cls: type[P], http: FakeHttp) -> P:
    """설정의 계정으로 해석한 제공자 — 전송기만 `http` 의 가짜 네트워크로."""
    provider = llm_provider.resolve(cls.name)
    assert isinstance(provider, cls)
    provider.transport = cls.transmitter(provider.options, network=http.network)
    return provider


def fake_anthropic(answers: list[Step]) -> FakeHttp:
    return FakeHttp(answers).serve(ANTHROPIC)


def fake_openai(answers: list[Step]) -> FakeHttp:
    return FakeHttp(answers).serve(OPENAI)


def sent(http: FakeHttp, index: int = 0) -> tuple[str, str, dict[str, str], dict[str, object]]:
    seen = http.requests[index]
    body: dict[str, object] = json.loads(seen.body or b"{}")
    return seen.method, seen.url, seen.headers, body


def recorded(name: str) -> Answer:
    data = json.loads((RECORDED / name).read_text())
    return Answer(int(data["status"]), json.dumps(data["body"]).encode())


REQUEST = LlmRequest("m", "sys", [Message("user", "hi")], 50, temperature=0.2)


def test_anthropic_recorded_ok() -> None:
    http = fake_anthropic([recorded("anthropic/messages.json")])
    with override_settings(SANDCORP_KIT=ai(PROVIDERS={"anthropic": {"API_KEY": "k-test"}})):
        answer = serving(AnthropicProvider, http).complete(REQUEST)
    method, url, headers, body = sent(http)
    assert (method, url) == ("POST", "https://api.anthropic.com/v1/messages")
    assert headers["x-api-key"] == "k-test" and headers["anthropic-version"] == "2023-06-01"
    assert body == {
        "model": "m",
        "max_tokens": 50,
        "system": "sys",
        "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.2,
        "thinking": {"type": "adaptive"},  # 늘 명시한다
    }
    assert answer.text == "Today: 3 bookings, 1 cancelled."
    assert answer.usage == Usage(input=2095, output=503, cached=100)
    assert not answer.refused


def test_anthropic_recorded_refusal_and_overloaded() -> None:
    http = fake_anthropic(
        [recorded("anthropic/messages-refusal.json"), recorded("anthropic/overloaded.json")]
    )
    provider = serving(AnthropicProvider, http)
    assert provider.complete(REQUEST).refused
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert caught.value.answered and caught.value.status == 529
    assert "Overloaded" in str(caught.value)


SCHEMA: dict[str, JSON] = {"type": "object"}


def test_anthropic_thinking_off_and_effort_are_sent() -> None:
    steps: list[Step] = [recorded("anthropic/messages.json")] * 2
    http = fake_anthropic(steps)
    provider = serving(AnthropicProvider, http)
    provider.complete(LlmRequest("m", "s", [Message("user", "x")], 50, thinking="off"))
    provider.complete(LlmRequest("m", "s", [Message("user", "x")], 50, effort="low"))
    assert sent(http, 0)[3]["thinking"] == {"type": "disabled"}
    assert "output_config" not in sent(http, 0)[3]
    assert sent(http, 1)[3]["thinking"] == {"type": "adaptive"}
    assert sent(http, 1)[3]["output_config"] == {"effort": "low"}


def test_anthropic_haiku_end_turn_is_normal_and_max_tokens_is_truncated() -> None:
    steps: list[Step] = [recorded("anthropic/messages-haiku-thinking.json")]
    steps += [recorded("anthropic/messages-truncated.json")] * 2
    http = fake_anthropic(steps)
    provider = serving(AnthropicProvider, http)
    ask = LlmRequest("m", "s", [Message("user", "x")], 50, response_schema=SCHEMA)
    ok = provider.complete(ask)
    assert (ok.stop_reason, ok.truncated, ok.json) == (
        "end_turn",
        False,
        {"items": [{"name": "a", "qty": 2}]},
    )
    assert ok.usage.output == 485
    with pytest.raises(ProviderError) as caught:  # JSON 을 기대하면 잘림은 「못 읽음」이 아니다
        provider.complete(ask)
    assert caught.value.truncated and caught.value.answered
    text = provider.complete(LlmRequest("m", "s", [Message("user", "x")], 50))
    assert (text.stop_reason, text.truncated) == ("max_tokens", True)


def test_run_reserves_thinking_room_and_marks_truncation(tenant: Tenant, clock: FixedClock) -> None:
    prompts.default_prompt("remote.summary", template="{{ x }}", params={"max_tokens": 50})
    steps: list[Step] = [recorded("anthropic/messages-truncated.json")] * 2
    http = fake_anthropic(steps)
    with llm_provider.override({"anthropic": serving(AnthropicProvider, http)}):
        on = service.run(WHO, "remote.summary", variables={"x": "hi"})
        off = service.run(
            WHO, "remote.summary", variables={"x": "hi"}, thinking="off", effort="low"
        )
    assert sent(http, 0)[3]["max_tokens"] == 50 + 2048  # 생각 몫 포함
    assert (sent(http, 1)[3]["max_tokens"], sent(http, 1)[3]["thinking"]) == (
        50,
        {"type": "disabled"},
    )
    assert (on.status, service.truncated(on), on.output["truncated"]) == ("ok", True, True)  # type: ignore[index]
    assert off.output["stop_reason"] == "max_tokens"  # type: ignore[index]
    with pytest.raises(ValueError, match="thinking"):
        service.run(WHO, "remote.summary", variables={"x": "hi"}, thinking="maybe")


def test_run_with_schema_truncated_is_error_output_truncated(
    tenant: Tenant, clock: FixedClock
) -> None:
    prompts.default_prompt(
        "remote.fill", template="{{ x }}", params={"max_tokens": 50}, output_schema=SCHEMA
    )
    with override_settings(SANDCORP_KIT=ai(ROUTES={"remote.fill": ["anthropic:claude-example"]})):
        http = fake_anthropic([recorded("anthropic/messages-truncated.json")])
        with llm_provider.override({"anthropic": serving(AnthropicProvider, http)}):
            run = service.run(WHO, "remote.fill", variables={"x": "hi"})
        assert (run.status, run.error_code, service.truncated(run)) == (
            "error",
            "output_truncated",
            True,
        )
        with pytest.raises(service.AiUnavailable) as caught:
            service.raise_for(run)
        assert caught.value.extra["reason"] == "truncated"
        assert run.usage["out"] == 512  # 호출은 과금됐다


def test_openai_recorded_ok_and_rate_limit() -> None:
    http = fake_openai(
        [recorded("openai/chat-completions.json"), recorded("openai/rate-limit.json")]
    )
    with override_settings(SANDCORP_KIT=ai(PROVIDERS={"openai": {"API_KEY": "k-test"}})):
        answer = serving(OpenAIProvider, http).complete(REQUEST)
        with pytest.raises(ProviderError) as caught:
            serving(OpenAIProvider, http).complete(REQUEST)
    _, url, headers, body = sent(http)
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer k-test"
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    assert body["max_completion_tokens"] == 50
    assert answer.text == "Today: 3 bookings, 1 cancelled."
    assert answer.usage == Usage(input=15, output=10, cached=4)  # 캐시 4는 입력에서 뺀다
    assert caught.value.status == 429


def test_json_output_parsed() -> None:
    body = json.loads((RECORDED / "anthropic/messages.json").read_text())
    body["body"]["content"] = [{"type": "text", "text": '```json\n{"summary": "ok"}\n```'}]
    http = fake_anthropic([Answer(200, json.dumps(body["body"]).encode())])
    schema: dict[str, JSON] = {"type": "object", "properties": {"summary": {"type": "string"}}}
    answer = serving(AnthropicProvider, http).complete(
        LlmRequest("m", "sys", [Message("user", "hi")], 50, response_schema=schema)
    )
    assert answer.json == {"summary": "ok"}
    assert "JSON 스키마" in str(sent(http)[3]["system"])


def test_connection_failure_is_unanswered() -> None:
    http = fake_openai(["connect"])
    with pytest.raises(ProviderError) as caught:
        serving(OpenAIProvider, http).complete(REQUEST)
    assert not caught.value.answered


def test_remote_route_falls_back_to_openai(tenant: Tenant, clock: FixedClock) -> None:
    prompts.default_prompt("remote.summary", template="{{ x }}", params={"max_tokens": 50})
    anthropic = serving(AnthropicProvider, fake_anthropic([recorded("anthropic/overloaded.json")]))
    openai = serving(OpenAIProvider, fake_openai([recorded("openai/chat-completions.json")]))
    with llm_provider.override({"anthropic": anthropic}), llm_provider.override({"openai": openai}):
        run = service.run(WHO, "remote.summary", variables={"x": "hi"})
    assert (run.status, run.provider, run.model) == ("ok", "openai", "gpt-example")
    assert run.usage == {"in": 15, "out": 10, "cached": 4}
    assert AiRun.objects.get(pk=run.fallback_from_id).provider == "anthropic"


def test_reply_lost_is_uncertain_and_not_retried_elsewhere(
    tenant: Tenant, clock: FixedClock
) -> None:
    """C10 — 요청을 보낸 뒤 응답을 잃으면(effect=possible) 대체 없이 예약액 정산·503."""
    prompts.default_prompt("remote.summary", template="{{ x }}", params={"max_tokens": 50})
    lost = fake_anthropic(["body"])
    openai = fake_openai([recorded("openai/chat-completions.json")])
    with (
        llm_provider.override({"anthropic": serving(AnthropicProvider, lost)}),
        llm_provider.override({"openai": serving(OpenAIProvider, openai)}),
    ):
        run = service.run(WHO, "remote.summary", variables={"x": "hi"})
    with pytest.raises(service.AiUnavailable):
        service.raise_for(run)
    assert AiRun.objects.get().pk == run.pk
    assert (run.provider, run.status, run.error_code) == (
        "anthropic",
        "error",
        "provider_uncertain",
    )
    reservation = UsageReservation.objects.get(pk=str(run.usage_reservation_id))
    assert run.cost_usd == Decimal(reservation.amounts["cost_usd"]) > 0  # 예약액으로 확정
    assert (reservation.status, _counter().reserved) == ("settled", 0)
    assert (len(lost.requests), openai.requests) == (1, [])


def test_connect_failure_falls_back_once(tenant: Tenant, clock: FixedClock) -> None:
    """effect=none(요청 바이트 0) — 다음 경로로 한 번 넘어간다."""
    prompts.default_prompt("remote.summary", template="{{ x }}", params={"max_tokens": 50})
    down = fake_anthropic(["connect"])
    openai = fake_openai([recorded("openai/chat-completions.json")])
    with (
        llm_provider.override({"anthropic": serving(AnthropicProvider, down)}),
        llm_provider.override({"openai": serving(OpenAIProvider, openai)}),
    ):
        run = service.run(WHO, "remote.summary", variables={"x": "hi"})
    assert (run.status, run.provider) == ("ok", "openai")
    assert AiRun.objects.get(pk=run.fallback_from_id).error_code == ""
    assert (down.requests, len(openai.requests)) == ([], 1)


@pytest.mark.parametrize("cls", [AnthropicProvider, OpenAIProvider])
def test_private_address_makes_no_connection(cls: type[AnthropicProvider | OpenAIProvider]) -> None:
    url = ANTHROPIC if cls is AnthropicProvider else OPENAI
    host = url.split("/")[2]
    http = FakeHttp([recorded("anthropic/messages.json")], dns={host: ["10.0.0.5"]})
    http.net.route(url, http._answer)
    provider = cls({}, account=AccountRef("ai.provider", cls.name, "default", "default"))
    provider.transport = cls.transmitter(provider.options, network=http.network)
    with pytest.raises(ProviderError) as caught:
        provider.complete(REQUEST)
    assert (caught.value.answered, caught.value.uncertain) == (False, False)
    assert (http.requests, http.net.calls) == ([], [])


@pytest.mark.parametrize(
    ("cls", "url", "name", "value"),
    [
        (AnthropicProvider, ANTHROPIC, "x-api-key", "k-test"),
        (OpenAIProvider, OPENAI, "authorization", "Bearer k-test"),
    ],
)
def test_api_key_goes_only_to_its_endpoint(
    cls: type[AnthropicProvider | OpenAIProvider], url: str, name: str, value: str
) -> None:
    """키는 정한 출처·POST·경로에만 붙는다 — 다른 경로로 보내면 붙지 않는다."""
    other = url.rsplit("/", 1)[0] + "/other"
    http = FakeHttp([Answer(200, b"{}"), Answer(200, b"{}")]).serve(url, other)
    provider = cls({"API_KEY": "k-test"}, account=AccountRef("ai.provider", cls.name, "a", "a"))
    transmitter = cls.transmitter(provider.options, network=http.network)
    transmitter.fetch(url, method="POST", body=b"{}")
    transmitter.fetch(other, method="POST", body=b"{}")
    first, second = ({k.lower(): v for k, v in seen.headers.items()} for seen in http.requests)
    assert first[name] == value
    assert name not in second


@pytest.mark.django_db(transaction=True)
def test_usage_link_migration_rolls_back() -> None:
    """0006(`cost_usd`·`usage_reservation`)을 되돌렸다 다시 적용한다 — 끝 상태로 돌아와야 한다."""

    def columns() -> list[str]:
        with connection.cursor() as cursor:
            description = connection.introspection.get_table_description(cursor, "kit_ai_airun")
        return [c.name for c in description]

    plan = rollback(MigrationExecutor(connection), [("kit_ai", "0005_airun_error_code")])
    try:
        assert "error_code" in columns()
        assert "cost_usd" not in columns() and "usage_reservation_id" not in columns()
        plan += rollback(MigrationExecutor(connection), [("kit_ai", "0004_rulerun_depth")])
        assert "error_code" not in columns()
    finally:
        restore(plan)  # 끝점으로 — 옛 표를 남기지 않는다
    assert {"cost_usd", "usage_reservation_id", "error_code"} <= set(columns())


def test_compat_vector_run_completed(tenant: Tenant, fake: FakeProvider) -> None:
    """호환 벡터 `core/events/ai.run.completed.json` — 정산·한도 거부 두 길."""
    with event_compat.recording("ai.run.completed") as seen:
        _run()
    event_compat.check("settled", seen, "ai.run.completed")
    limited = override_settings(SANDCORP_KIT=ai(1))
    with event_compat.recording("ai.run.completed") as seen, limited:
        _run()
    event_compat.check("budget_exceeded", seen, "ai.run.completed")


def _event_rows() -> int:
    return Outbox.objects.filter(topic=events.TOPIC).count()


@pytest.mark.parametrize("limit", [None, 1], ids=["settle", "budget_exceeded"])
def test_run_completed_signal_inside_settle_then_subscriber_row(
    tenant: Tenant, fake: FakeProvider, limit: int | None
) -> None:
    """M0.2 ⑤ AI 정산과의 순서 — 동기 신호는 정산(한도 거부) 트랜잭션 **안**에서 구독 행보다
    먼저 나가고, 구독 행은 같은 트랜잭션에 쓰여 커밋 뒤에만 배달된다."""
    base = len(connection.atomic_blocks)
    inside: list[tuple[bool, int]] = []

    def receive(sender: object, run: AiRun, **kwargs: object) -> None:
        inside.append((len(connection.atomic_blocks) > base, _event_rows()))

    run_completed.connect(receive, weak=False, dispatch_uid="t:inside")
    limited = override_settings(SANDCORP_KIT=ai(limit)) if limit else nullcontext()
    try:
        with event_compat.recording("ai.run.completed"), limited:
            run = _run()
    finally:
        run_completed.disconnect(dispatch_uid="t:inside")
    assert inside == [(True, 0)]  # 트랜잭션 안, 구독 행은 아직
    assert run.status == ("budget_exceeded" if limit else "ok")
    [row] = Outbox.objects.filter(topic=events.TOPIC)
    envelope = events.EventEnvelope.from_json(cast(Any, row.payload)["envelope"])
    assert (envelope.name, envelope.payload) == ("ai.run.completed", {"run": run.pk})
    assert envelope.aggregate == f"kit_ai.AiRun:{run.pk}"
    assert envelope.tenant_id == str(tenant.pk)


def test_run_completed_rollback_drops_receiver_writes_and_rows(
    tenant: Tenant, fake: FakeProvider
) -> None:
    """정산 롤백 → 신호 수신자의 쓰기도 롤백, 구독 행 0."""

    def receive(sender: object, run: AiRun, **kwargs: object) -> None:
        Tenant.objects.create(slug="written-in-signal", name="롤백될 쓰기")
        raise RuntimeError("수신자 실패")

    run_completed.connect(receive, weak=False, dispatch_uid="t:rollback")
    try:
        with event_compat.recording("ai.run.completed"), pytest.raises(RuntimeError):
            _run()
    finally:
        run_completed.disconnect(dispatch_uid="t:rollback")
    assert not Tenant.objects.filter(slug="written-in-signal").exists()
    assert _event_rows() == 0
