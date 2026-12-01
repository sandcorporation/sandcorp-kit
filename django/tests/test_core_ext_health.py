"""어댑터 health 규칙(M0.1 「health」, X02) — 제공자별 끝점·실행기·`kit_check --health`.

- 제공자: anthropic·openai `GET /v1/models`, solapi `GET /messages/v4/list?limit=1` — 상태코드만.
  2xx ok·429 degraded·그 밖 down("HTTP 500")·관문 거부(사설 주소) down. 키는 health 끝점에만.
- 실행기(`core.ext.health.run`): 중복 제거, 15분 재사용, 429 백오프, 동시 4, 전체 예산 → unknown,
  예외 → 이름만, 막힌 DNS → 기한 안에 down.
- `kit_check --health`: down → 종료 1, degraded → 경고. 기본 `kit_check`·`check` 는
  health 를 부르지 않는다.
"""

from __future__ import annotations

import io
import threading
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import ClassVar

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from sandcorp_kit.ai.providers import AnthropicProvider, FakeProvider, OpenAIProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.ext import AccountRef, Adapter, health
from sandcorp_kit.core.ext.adapter import Health, HealthStatus
from sandcorp_kit.core.ext.health import Target
from sandcorp_kit.core.ext.testing import accounts
from sandcorp_kit.core.outbound.testing import FakeNetwork
from sandcorp_kit.notify.solapi import SolapiChannel
from tests.fake_http import Answer, FakeHttp

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
OK, DEGRADED, DOWN, UNKNOWN = (
    HealthStatus.OK,
    HealthStatus.DEGRADED,
    HealthStatus.DOWN,
    HealthStatus.UNKNOWN,
)


@pytest.fixture(autouse=True)
def fresh() -> Iterator[None]:
    health.forget()
    yield
    health.forget()


# --- 제공자별 health 끝점 ---

type Make = Callable[[FakeHttp], Adapter]


def _anthropic(http: FakeHttp, base: str = "https://api.anthropic.com") -> AnthropicProvider:
    options = {"API_KEY": "k-anthropic", "BASE_URL": base}
    p = AnthropicProvider(options, account=AccountRef("ai.provider", "anthropic", "a", "a"))
    p.health_transport = AnthropicProvider.health_transmitter(options, network=http.network)
    return p


def _openai(http: FakeHttp) -> OpenAIProvider:
    options = {"API_KEY": "k-openai"}
    p = OpenAIProvider(options, account=AccountRef("ai.provider", "openai", "o", "o"))
    p.health_transport = OpenAIProvider.health_transmitter(options, network=http.network)
    return p


def _solapi(http: FakeHttp) -> SolapiChannel:
    options = {"API_KEY": "k-solapi", "API_SECRET": "s-solapi", "SENDER": "0200000000"}
    c = SolapiChannel(options, account=AccountRef("notify.channel", "solapi", "s", "s"))
    c.health_transport = SolapiChannel.health_transmitter(options, network=http.network)
    return c


# 이름 → (만들기, health URL, 키 머리, 키 값 조각)
PROVIDERS: dict[str, tuple[Make, str, str, str]] = {
    "anthropic": (_anthropic, "https://api.anthropic.com/v1/models", "x-api-key", "k-anthropic"),
    "openai": (_openai, "https://api.openai.com/v1/models", "authorization", "k-openai"),
    "solapi": (
        _solapi,
        "https://api.solapi.com/messages/v4/list?limit=1",
        "authorization",
        "k-solapi",
    ),
}


@pytest.mark.parametrize(
    ("status", "expected", "detail"),
    [(200, OK, "HTTP 200"), (429, DEGRADED, "HTTP 429"), (500, DOWN, "HTTP 500")],
)
@pytest.mark.parametrize("name", sorted(PROVIDERS))
def test_provider_health_reads_status_code_only(
    name: str, status: int, expected: HealthStatus, detail: str
) -> None:
    make, url, header, secret = PROVIDERS[name]
    http = FakeHttp([Answer(status, b'{"secret": "body-not-read"}')])
    http.serve(url.split("?", 1)[0])
    with use_clock(FixedClock(NOON)):
        found = make(http).health()
    assert (found.status, found.detail) == (expected, detail)
    [seen] = http.requests
    assert (seen.method, seen.url) == ("GET", url)
    headers = {k.lower(): v for k, v in seen.headers.items()}
    assert secret in headers[header]


@pytest.mark.parametrize("name", sorted(PROVIDERS))
def test_health_key_goes_only_to_health_endpoint(name: str) -> None:
    """health 전송기의 키는 그 끝점(GET)에만 — 같은 출처의 다른 경로에는 키 없이."""
    _, url, header, _ = PROVIDERS[name]
    origin = url.split("/", 3)
    other = f"{origin[0]}//{origin[2]}/other"
    http = FakeHttp([Answer(200)]).serve(other)
    make = PROVIDERS[name][0]
    adapter = make(FakeHttp())
    sender = type(adapter).health_transmitter(adapter.options, network=http.network)  # type: ignore[attr-defined]
    with use_clock(FixedClock(NOON)):
        sender.fetch(other)
    [seen] = http.requests
    assert header not in {k.lower() for k in seen.headers}


def test_private_address_is_down_without_request() -> None:
    http = FakeHttp(dns={"llm.internal.test": ["10.0.0.5"]})
    http.serve("https://llm.internal.test/v1/models")
    found = _anthropic(http, base="https://llm.internal.test").health()
    assert found.status is DOWN and found.detail.startswith("관문 거부")
    assert http.requests == []


def test_fake_health_is_ok_without_network() -> None:
    assert _sd(FakeProvider().health()) == (OK, "")


# --- 실행기 ---


class Probe(Adapter):
    """정한 결과를 돌려주고 부른 횟수를 센다."""

    fake: ClassVar[bool] = True

    def __init__(self, answer: Callable[[], Health]) -> None:
        super().__init__({}, account=AccountRef("x.probe", "probe", "p", "p"))
        self.answer = answer
        self.calls = 0

    def health(self) -> Health:
        self.calls += 1
        return self.answer()


def _target(probe: Probe, ident: str = "p", made: list[str] | None = None) -> Target:
    def make() -> Adapter:
        if made is not None:
            made.append(ident)
        return probe

    return Target("x.probe", "probe", ident, ident, make)


def _sd(h: Health) -> tuple[HealthStatus, str]:
    return (h.status, h.detail)


def _statuses(results: Sequence[health.Result]) -> list[HealthStatus]:
    return [r.health.status for r in results]


def test_deadline_constants() -> None:
    assert (health.DEADLINE, health.BUDGET, health.WORKERS) == (3.0, 20.0, 4)
    assert health.REUSE.total_seconds() == 15 * 60
    assert health.BACKOFF_MAX.total_seconds() == 4 * 3600


def test_targets_dedupe_binding_and_adapters_account() -> None:
    """경로가 부르는 anthropic 바인딩과 `ADAPTERS` 의 같은 계정 → 대상 하나."""
    kit = {
        "AI": {"ROUTES": {"summary.daily": ["anthropic:m"]}, "PRICES": {}},
        "ADAPTERS": accounts("ai.provider", {"anthropic": {"API_KEY": "k-a"}}),
    }
    with override_settings(SANDCORP_KIT=kit):
        found = [t for t in health.targets() if t.slot == "ai.provider"]
    assert [(t.adapter, t.alias, t.account) for t in found] == [
        ("anthropic", "default", "anthropic-test")
    ]


def test_same_account_reused_for_fifteen_minutes() -> None:
    clock = FixedClock(NOON)
    probe = Probe(lambda: Health(OK))
    made: list[str] = []
    with use_clock(clock):
        first = health.run([_target(probe, made=made)])
        again = health.run([_target(probe, made=made)])
        clock.advance(15 * 60)
        later = health.run([_target(probe, made=made)])
    assert [r.reused for r in (*first, *again, *later)] == [False, True, False]
    assert (probe.calls, made) == (2, ["p", "p"])


def test_degraded_doubles_interval_up_to_four_hours() -> None:
    clock = FixedClock(NOON)
    probe = Probe(lambda: Health(DEGRADED, "HTTP 429"))
    with use_clock(clock):
        health.run([_target(probe)])  # 다음 간격 30분
        clock.advance(15 * 60)
        assert health.run([_target(probe)])[0].reused
        clock.advance(15 * 60)
        assert not health.run([_target(probe)])[0].reused  # 다음 60분
        clock.advance(59 * 60)
        assert health.run([_target(probe)])[0].reused
        for _ in range(6):  # 120·240·240… 분
            clock.advance(4 * 3600)
            assert not health.run([_target(probe)])[0].reused
        clock.advance(4 * 3600 - 60)
        assert health.run([_target(probe)])[0].reused
    assert probe.calls == 8


def test_at_most_four_at_once() -> None:
    lock = threading.Lock()
    running = [0, 0]  # 지금, 최대
    release = threading.Event()

    def slow() -> Health:
        with lock:
            running[0] += 1
            running[1] = max(running[1], running[0])
            if running[0] == 4:
                release.set()
        release.wait(1.0)
        with lock:
            running[0] -= 1
        return Health(OK)

    results = health.run([_target(Probe(slow), str(i)) for i in range(6)], deadline=2.0)
    assert _statuses(results) == [OK] * 6
    assert running[1] == 4


def test_budget_exhausted_is_unknown() -> None:
    gate = threading.Event()
    try:
        results = health.run(
            [_target(Probe(lambda: (gate.wait(2.0), Health(OK))[1]), str(i)) for i in range(6)],
            deadline=2.0,
            budget=0.05,
        )
    finally:
        gate.set()
    assert _statuses(results) == [UNKNOWN] * 6
    assert {r.health.detail for r in results} == {"전체 예산 초과"}


def test_exception_is_down_with_class_name_only() -> None:
    def boom() -> Health:
        raise RuntimeError("k-secret-in-message")

    [found] = health.run([_target(Probe(boom))])
    assert _sd(found.health) == (DOWN, "RuntimeError")


class _BlockedDns(FakeNetwork):
    """이름 해석이 `gate` 가 열릴 때까지 막힌다."""

    def __init__(self, gate: threading.Event) -> None:
        super().__init__()
        self.gate = gate

    def resolve(self, host: str, port: int) -> Sequence[str]:
        self.gate.wait(5.0)
        raise OSError("해석 실패")


def test_blocked_dns_is_down_within_deadline() -> None:
    gate = threading.Event()
    options = {"API_KEY": "k-anthropic"}
    p = AnthropicProvider(options, account=AccountRef("ai.provider", "anthropic", "a", "a"))
    p.health_transport = AnthropicProvider.health_transmitter(
        options, network=_BlockedDns(gate).network
    )
    target = Target("ai.provider", "anthropic", "a", "a", lambda: p)
    try:
        [found] = health.run([target], deadline=0.1)
    finally:
        gate.set()
    assert _sd(found.health) == (DOWN, "기한 0.1초 초과")


def test_boundary_problem_is_unknown_without_making() -> None:
    [found] = health.run([Target("x.probe", "-", "-", "-", None, "모르는 어댑터")])
    assert _sd(found.health) == (UNKNOWN, "모르는 어댑터")


# --- kit_check --health ---


class Down(FakeProvider):
    def health(self) -> Health:
        return Health(DOWN, "HTTP 500")


class Slow(FakeProvider):
    def health(self) -> Health:
        return Health(DEGRADED, "HTTP 429")


def test_kit_check_health_down_exits_1(db: None) -> None:
    out, err = io.StringIO(), io.StringIO()
    with llm_provider.override({"fake": Down()}), pytest.raises(CommandError):
        call_command("kit_check", "--health", stdout=out, stderr=err)
    assert "ai.provider\tfake\tdefault\tdown\tHTTP 500" in out.getvalue()


def test_kit_check_health_degraded_warns(db: None) -> None:
    out, err = io.StringIO(), io.StringIO()
    with llm_provider.override({"fake": Slow()}):
        call_command("kit_check", "--health", stdout=out, stderr=err)
    assert "경고: ai.provider\tfake\tdefault\tdegraded\tHTTP 429" in err.getvalue()
    assert "kit_check: 문제 없음" in out.getvalue()


def test_default_kit_check_and_check_ignore_health(
    db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """계정이 모두 down 이어도 기동 점검(기본 `kit_check`·`check`)은 health 를 부르지 않고 통과."""
    called: list[str] = []

    def counted(self: Down) -> Health:
        called.append("x")
        return Health(DOWN)

    monkeypatch.setattr(Down, "health", counted)
    with llm_provider.override({"fake": Down()}):
        call_command("kit_check", stdout=io.StringIO(), stderr=io.StringIO())
        call_command("check", stdout=io.StringIO(), stderr=io.StringIO())
    assert called == []
