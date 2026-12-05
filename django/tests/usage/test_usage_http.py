"""입구 `UsageGuardMiddleware`·`@usage_limited(subject=, keys=)`·MCP 도구 — 성공·거부."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.conf import settings as django_settings
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import set_request_principal
from sandcorp_kit.usage import counters
from sandcorp_kit.usage.errors import LimitKeyMissing, UsageLimitExceeded
from sandcorp_kit.usage.guard import usage_limited
from sandcorp_kit.usage.middleware import UsageGuardMiddleware
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.rules import Rule
from tests.usage_helpers import NOON, usage_rules

pytestmark = pytest.mark.django_db

PROXY = "10.0.0.1"
ROUTES = {
    "HTTP": {
        "ROUTES": [
            {
                "prefix": "/api/chat",
                "call_type": "chat",
                "keys": {"visitor": "header:X-Visitor-Id"},
            },
            {"prefix": "/api/chat/long", "call_type": "long"},
            {"prefix": "/api/ip", "call_type": "ipcall", "keys": {"ip": "ip"}},
        ]
    }
}


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@contextmanager
def trusted(*proxies: str) -> Iterator[None]:
    kit: dict[str, Any] = copy.deepcopy(django_settings.SANDCORP_KIT)
    usage = kit["USAGE"]
    kit["AUDIT"] = {**kit.get("AUDIT", {}), "TRUSTED_PROXIES": list(proxies)}
    kit["USAGE"] = usage
    with override_settings(SANDCORP_KIT=kit):
        yield


def _get(
    path: str, *, remote: str = "198.51.100.7", user: Principal | None = None, **headers: str
) -> HttpResponse:
    extra: dict[str, Any] = {"REMOTE_ADDR": remote, **headers}
    request = RequestFactory().get(path, **extra)
    if user is not None:
        set_request_principal(request, user)
    return UsageGuardMiddleware(lambda r: HttpResponse("ok"))(request)


def _counters() -> dict[tuple[str, str], int]:
    return {(c.rule_key, c.scope_key): c.used for c in UsageCounter.objects.all()}


def test_middleware_passes_then_answers_429_with_retry_after_and_skips_the_view(
    hanbit: Tenant,
) -> None:
    rule = Rule("chat.tenant.minute", limit=2, window="minute", entry="http")
    calls: list[str] = []

    def view(request: HttpRequest) -> HttpResponse:
        calls.append(request.path)
        return HttpResponse("ok")

    request = RequestFactory().get("/api/chat/x", HTTP_X_VISITOR_ID="v")
    middleware = UsageGuardMiddleware(view)
    with usage_rules(rule, config=ROUTES), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert [middleware(request).status_code for _ in range(2)] == [200, 200]
        answer = middleware(request)
    assert answer.status_code == 429
    assert answer["Retry-After"] == "60"
    assert calls == ["/api/chat/x", "/api/chat/x"]  # 3번째는 뷰까지 가지 않았다


def test_middleware_ignores_paths_outside_the_route_table(hanbit: Tenant) -> None:
    rule = Rule("chat.tenant.minute", limit=0, window="minute", entry="http")
    with usage_rules(rule, config=ROUTES), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert _get("/api/other").status_code == 200
        assert _counters() == {}


def test_longest_route_prefix_wins(hanbit: Tenant) -> None:
    short = Rule("chat.tenant.day", limit=5, entry="http", call_types=("chat",))
    long = Rule("long.tenant.day", limit=5, entry="http", call_types=("long",))
    with usage_rules(short, long, config=ROUTES), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        _get("/api/chat/long/1")
        assert _counters() == {("long.tenant.day", "-"): 1}


def test_middleware_reads_the_visitor_header_and_closes_without_it(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.minute", limit=1, scope="key:visitor", window="minute", entry="http")
    with usage_rules(rule, config=ROUTES), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert _get("/api/chat", HTTP_X_VISITOR_ID="a").status_code == 200
        assert _get("/api/chat", HTTP_X_VISITOR_ID="b").status_code == 200
        assert _get("/api/chat", HTTP_X_VISITOR_ID="a").status_code == 429
        closed = _get("/api/chat")
    assert closed.status_code == 400
    assert b"limit_key_missing" in closed.content


def test_middleware_counts_the_subject_from_the_request_principal(hanbit: Tenant) -> None:
    rule = Rule("chat.subject.day", limit=1, scope="subject", entry="http")
    alice = Principal(iss="kit", sub="alice", kind="user", via="web", tenant_id=hanbit.pk)
    bob = Principal(iss="kit", sub="bob", kind="user", via="web", tenant_id=hanbit.pk)
    with usage_rules(rule, config=ROUTES), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert _get("/api/chat", user=alice).status_code == 200
        assert _get("/api/chat", user=bob).status_code == 200
        assert _get("/api/chat", user=alice).status_code == 429
        assert sorted(_counters()) == [
            ("chat.subject.day", "user:alice"),
            ("chat.subject.day", "user:bob"),
        ]


def test_raw_xff_is_ignored_without_a_trusted_proxy(hanbit: Tenant) -> None:
    rule = Rule("ip.ip.minute", limit=1, scope="key:ip", window="minute", entry="http")
    with usage_rules(rule, config=ROUTES), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert _get("/api/ip", HTTP_X_FORWARDED_FOR="1.1.1.1").status_code == 200
        # 같은 REMOTE_ADDR 에서 XFF 만 바꿔도 같은 카운터
        assert _get("/api/ip", HTTP_X_FORWARDED_FOR="2.2.2.2").status_code == 429


def test_xff_is_read_only_behind_a_trusted_proxy_and_never_stored_raw(hanbit: Tenant) -> None:
    rule = Rule("ip.ip.minute", limit=1, scope="key:ip", window="minute", entry="http")
    with usage_rules(rule, config=ROUTES), trusted("10.0.0.0/8"), with_tenant(hanbit):
        with use_clock(FixedClock(NOON)):
            assert _get("/api/ip", remote=PROXY, HTTP_X_FORWARDED_FOR="1.1.1.1").status_code == 200
            assert _get("/api/ip", remote=PROXY, HTTP_X_FORWARDED_FOR="2.2.2.2").status_code == 200
            assert _get("/api/ip", remote=PROXY, HTTP_X_FORWARDED_FOR="1.1.1.1").status_code == 429
        keys = [key for _, key in _counters()]
    assert len(keys) == 2 and all(key.startswith("ip:") for key in keys)
    assert not any("1.1.1.1" in key or "2.2.2.2" in key for key in keys)


def test_client_forged_xff_left_of_the_proxy_does_not_dodge_the_limit(hanbit: Tenant) -> None:
    rule = Rule("ip.ip.minute", limit=1, scope="key:ip", window="minute", entry="http")
    with (
        usage_rules(rule, config=ROUTES),
        trusted("10.0.0.0/8"),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
    ):
        forged = "9.9.9.1, 203.0.113.5"  # 오른쪽부터 읽는다 — 클라이언트는 203.0.113.5
        assert _get("/api/ip", remote=PROXY, HTTP_X_FORWARDED_FOR=forged).status_code == 200
        forged = "9.9.9.2, 203.0.113.5"
        assert _get("/api/ip", remote=PROXY, HTTP_X_FORWARDED_FOR=forged).status_code == 429


# --- 데코레이터 -------------------------------------------------------------------------


def test_decorator_reads_subject_and_keys_from_the_request(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.day", limit=1, scope="key:visitor", entry="http")
    sub = Rule("chat.subject.day", limit=1, scope="subject", entry="http")

    @usage_limited("chat", keys={"visitor": "header:X-Visitor-Id"})
    def view(request: HttpRequest) -> str:
        return "ok"

    def call(visitor: str, name: str) -> str:
        request = RequestFactory().get("/x", HTTP_X_VISITOR_ID=visitor)
        set_request_principal(
            request, Principal(iss="kit", sub=name, kind="user", via="web", tenant_id=hanbit.pk)
        )
        return view(request)

    with usage_rules(rule, sub), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert call("a", "alice") == "ok"
        assert call("b", "bob") == "ok"
        with pytest.raises(UsageLimitExceeded):
            call("a", "carol")  # 방문자 a 가 이미 썼다
        assert sorted(_counters()) == [
            ("chat.subject.day", "user:alice"),
            ("chat.subject.day", "user:bob"),
            ("chat.visitor.day", "a"),
            ("chat.visitor.day", "b"),
        ]  # carol 은 거절 — 롤백돼 남지 않는다


def test_decorator_with_callable_sources_and_a_missing_key(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.day", limit=1, scope="key:visitor", entry="http")

    @usage_limited("chat", subject=lambda who, **_: who, keys={"visitor": lambda who, **_: who})
    def view(who: str) -> str:
        return who

    with usage_rules(rule), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert view("a") == "a"
        with pytest.raises(UsageLimitExceeded):
            view("a")
        with pytest.raises(LimitKeyMissing):
            view("")  # 빈 값 = 키가 빠졌다


def test_decorator_without_a_request_closes_on_a_missing_header_key(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.day", limit=1, scope="key:visitor", entry="http")

    @usage_limited("chat", keys={"visitor": "header:X-Visitor-Id"})
    def view() -> str:
        return "ok"

    with usage_rules(rule), with_tenant(hanbit), pytest.raises(LimitKeyMissing):
        view()


def test_missing_key_is_not_a_counter_when_called_directly(hanbit: Tenant) -> None:
    rule = Rule("chat.visitor.day", limit=1, scope="key:visitor", entry="http")
    with (
        usage_rules(rule),
        with_tenant(hanbit),
        use_clock(FixedClock(NOON)),
        pytest.raises(LimitKeyMissing),
    ):
        counters.consume("http", "chat", keys={"other": "x"})
