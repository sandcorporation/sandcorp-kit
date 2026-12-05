"""데모 시나리오 — 채팅 `POST /api/chat` 의 사용량 기록과 하루 한도(spec/modules/usage.md).

한 번 부르면 오늘(서울) 일 버킷에 요청 1·토큰·비용(USD)이 쌓이고, 하루 한도를 넘으면 429 +
`Retry-After`(자정까지 올림 초). 다른 테넌트는 영향이 없고, `record` 자체는 막히지 않는다.
외부 호출 없음 — 모델은 fake(`demo-small`).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.usage import service
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from tests.people import login, member
from tests.shared_rows import shared_fixture

HANBIT = {"X-Tenant": "hanbit", "X-Visitor-Id": "visitor-1"}  # 채팅 앞문이 방문자 키를 읽는다
DAON = {"X-Tenant": "daon", "X-Visitor-Id": "visitor-1"}
NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)  # 서울 12:00


@dataclass
class World:
    hanbit: Tenant
    daon: Tenant
    teacher: Client
    daon_teacher: Client
    outsider: Client


@dataclass
class Rows:
    hanbit: Tenant
    daon: Tenant
    teacher: Membership
    daon_teacher: Membership
    outsider: Membership


def _build_world() -> Rows:
    with use_clock(FixedClock(NOON)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        daon = Tenant.objects.create(slug="daon", name="다온")
        return Rows(
            hanbit,
            daon,
            member(hanbit, "teacher", "staff"),
            member(daon, "daon_teacher", "staff"),
            member(hanbit, "outsider"),  # 역할이 없다 — 스코프 없음
        )


@contextmanager
def _enter_world(rows: Rows) -> Iterator[World]:
    with use_clock(FixedClock(NOON)):
        yield World(
            rows.hanbit,
            rows.daon,
            login(rows.teacher),
            login(rows.daon_teacher),
            login(rows.outsider),
        )


world = shared_fixture(_build_world, _enter_world, name="world")


def _visitor(name: str) -> dict[str, str]:
    return {**HANBIT, "X-Visitor-Id": name}


def _system(tenant: Tenant) -> Principal:
    return Principal(iss="kit", sub="sys", kind="system", via="job", tenant_id=tenant.pk)


def _usage(**changes: object) -> override_settings:
    kit = dict(settings.SANDCORP_KIT)
    kit["USAGE"] = {**cast(dict[str, object], kit["USAGE"]), **changes}
    return override_settings(SANDCORP_KIT=kit)


def _limit(value: int) -> override_settings:
    return _usage(RULES=[{"key": "chat.tenant.day", "limit": value}])


def test_one_chat_records_todays_kst_bucket(world: World) -> None:
    with use_clock(FixedClock(NOON)):
        reply = world.teacher.post("/api/chat", headers=HANBIT)
    assert reply.status_code == 200
    text = reply.json()["reply"]
    with with_tenant(world.hanbit):
        bucket = UsageBucket.objects.get()
        counters = {c.rule_key: c for c in UsageCounter.objects.all()}
    counter = counters["chat.tenant.day"]
    assert counters["llm.tenant.day"].used == 1  # 호출 입구(`record`)는 자기 규칙을 센다
    assert (bucket.date, bucket.call_type, bucket.model) == (
        date(2026, 3, 10),
        "chat",
        "fake:demo-small",
    )
    assert (bucket.requests, bucket.input_tokens, bucket.output_tokens) == (1, 20, len(text))
    assert bucket.cost_usd == Decimal("0.000240")  # (20 × 3 + 12 × 15) / 10⁶
    assert (bucket.unpriced_requests, bucket.cached_tokens) == (0, 0)
    assert (counter.rule_key, counter.window_key, counter.used) == (
        "chat.tenant.day",
        "2026-03-10",
        1,
    )


def test_over_the_daily_limit_is_429_with_retry_after_until_kst_midnight(world: World) -> None:
    with use_clock(FixedClock(NOON)), _limit(2):
        done = [world.teacher.post("/api/chat", headers=HANBIT).status_code for _ in range(2)]
        blocked = world.teacher.post("/api/chat", headers=HANBIT)
    assert done == [200, 200]
    assert blocked.status_code == 429
    assert blocked["Retry-After"] == "43200"  # 서울 낮 12시 → 자정까지 12시간
    body = blocked.json()
    assert body["error"] == "usage_limit_exceeded"
    assert (body["rule"], body["window"]) == ("chat.tenant.day", "day")
    assert "limit" not in body and "used" not in body  # 한도 값·사용량은 내지 않는다
    with with_tenant(world.hanbit):
        assert UsageBucket.objects.get().requests == 2  # 막힌 요청은 기록되지 않았다
        assert UsageCounter.objects.get(rule_key="chat.tenant.day").used == 2


def test_other_tenant_still_passes(world: World) -> None:
    with use_clock(FixedClock(NOON)), _limit(1):
        assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 200
        assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 429
        assert world.daon_teacher.post("/api/chat", headers=DAON).status_code == 200
    with with_tenant(world.daon):
        assert UsageBucket.objects.get().requests == 1


def test_limit_resets_at_the_next_kst_day(world: World) -> None:
    with _limit(1):
        with use_clock(FixedClock(NOON)):
            assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 200
            assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 429
        with use_clock(FixedClock(datetime(2026, 3, 10, 15, 0, tzinfo=UTC))):  # 서울 3/11 00:00
            assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 200
    with with_tenant(world.hanbit):
        assert sorted(b.date for b in UsageBucket.objects.all()) == [
            date(2026, 3, 10),
            date(2026, 3, 11),
        ]


def test_record_itself_is_never_blocked(world: World) -> None:
    """채팅 규칙이 꽉 차도 `record` 는 막히지 않는다 — 이미 일어난 호출이다."""
    with use_clock(FixedClock(NOON)), _limit(1):
        world.teacher.post("/api/chat", headers=HANBIT)
        assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 429
        with with_tenant(world.hanbit):
            service.record(
                _system(world.hanbit), call_type="chat", provider="fake", model="demo-small"
            )
            assert UsageBucket.objects.get().requests == 2


def test_unknown_model_counts_unpriced_not_zero_cost(world: World) -> None:
    with use_clock(FixedClock(NOON)), with_tenant(world.hanbit):
        got = service.record(
            _system(world.hanbit),
            call_type="chat",
            provider="fake",
            model="not-in-the-price-table",
        )
        bucket = UsageBucket.objects.get()
    assert got.cost_usd is None and got.unpriced
    assert (bucket.requests, bucket.unpriced_requests, bucket.cost_usd) == (1, 1, Decimal("0"))


def test_no_price_table_entry_still_serves_the_chat(world: World) -> None:
    with use_clock(FixedClock(NOON)), _usage(PRICES={}):
        assert world.teacher.post("/api/chat", headers=HANBIT).status_code == 200
    with with_tenant(world.hanbit):
        bucket = UsageBucket.objects.get()
    assert (bucket.requests, bucket.unpriced_requests) == (1, 1)


def test_denied_and_anonymous_calls_do_not_use_the_limit(world: World) -> None:
    with use_clock(FixedClock(NOON)), _limit(1):
        assert world.outsider.post("/api/chat", headers=_visitor("v-out")).status_code == 403
        assert Client().post("/api/chat", headers=_visitor("v-anon")).status_code in (401, 403)
        assert (
            world.teacher.post("/api/chat", headers=HANBIT).status_code == 200
        )  # 한도는 안 닳았다
    with with_tenant(world.hanbit):
        assert UsageCounter.objects.get(rule_key="chat.tenant.day").used == 1


def test_only_post(world: World) -> None:
    with use_clock(FixedClock(NOON)):
        assert world.teacher.get("/api/chat", headers=HANBIT).status_code == 405
    with with_tenant(world.hanbit):
        # 앞문(경로 표)은 메서드를 가리지 않고 센다. 막힌 메서드가 뷰의 일 한도를 쓰지는 않는다.
        assert not UsageCounter.objects.filter(rule_key="chat.tenant.day").exists()


# --- 채팅 앞문(경로 표 `/api/chat`): 방문자 분당 3·테넌트 분당 10·IP ---------------------


def _chat(client: Client, visitor: str = "visitor-1", **extra: str) -> int:
    headers = {**HANBIT, "X-Visitor-Id": visitor, **extra}
    return client.post("/api/chat", headers=headers).status_code


def test_fourth_call_of_one_visitor_within_a_minute_is_429(world: World) -> None:
    with use_clock(FixedClock(NOON)):
        codes = [_chat(world.teacher) for _ in range(3)]
        blocked = world.teacher.post("/api/chat", headers=HANBIT)
    assert codes == [200, 200, 200]
    assert blocked.status_code == 429
    assert blocked["Retry-After"] == "60"  # NOON 은 분 경계 — 다음 분까지 60초
    body = blocked.json()
    assert (body["error"], body["rule"], body["window"]) == (
        "usage_limit_exceeded",
        "chat.visitor.minute",
        "minute",
    )
    with with_tenant(world.hanbit):
        assert UsageBucket.objects.get().requests == 3  # 막힌 요청은 뷰까지 가지 않았다


def test_another_visitor_is_not_blocked_but_the_tenant_minute_limit_counts_all(
    world: World,
) -> None:
    with use_clock(FixedClock(NOON)):
        passed = [_chat(world.teacher, f"v{n}") for n in range(10)]
        eleventh = world.teacher.post("/api/chat", headers=_visitor("v10"))
    assert passed == [200] * 10
    assert eleventh.status_code == 429
    assert eleventh.json()["rule"] == "chat.tenant.minute"


def test_the_minute_window_resets_and_other_tenants_are_separate(world: World) -> None:
    with use_clock(FixedClock(NOON)):
        assert [_chat(world.teacher) for _ in range(4)] == [200, 200, 200, 429]
        assert world.daon_teacher.post("/api/chat", headers=DAON).status_code == 200
    with use_clock(FixedClock(datetime(2026, 3, 10, 3, 1, tzinfo=UTC))):
        assert _chat(world.teacher) == 200


def test_missing_visitor_header_is_closed_with_limit_key_missing(world: World) -> None:
    with use_clock(FixedClock(NOON)):
        reply = world.teacher.post("/api/chat", headers={"X-Tenant": "hanbit"})
    assert reply.status_code == 400
    assert reply.json()["error"] == "limit_key_missing"
    with with_tenant(world.hanbit):
        assert UsageCounter.objects.count() == 0  # 아무 카운터도 올리기 전에 닫혔다


def _ip_limit(limit: int, trusted: list[str] | None = None) -> override_settings:
    kit = dict(settings.SANDCORP_KIT)
    kit["USAGE"] = {
        **cast(dict[str, object], kit["USAGE"]),
        "RULES": [{"key": "chat.ip.minute", "limit": limit}],
    }
    audit = {**cast(dict[str, object], kit["AUDIT"])}
    if trusted is None:
        audit.pop("TRUSTED_PROXIES", None)
    else:
        audit["TRUSTED_PROXIES"] = trusted
    kit["AUDIT"] = audit
    return override_settings(SANDCORP_KIT=kit)


def test_raw_x_forwarded_for_does_not_change_the_ip_key(world: World) -> None:
    """프록시를 믿지 않으면 헤더로 주소를 바꿔 한도를 피할 수 없다."""
    with use_clock(FixedClock(NOON)), _ip_limit(2):
        codes = [
            _chat(world.teacher, f"v{n}", **{"X-Forwarded-For": f"203.0.113.{n}"}) for n in range(3)
        ]
    assert codes == [200, 200, 429]


def test_x_forwarded_for_counts_only_behind_a_trusted_proxy(world: World) -> None:
    with use_clock(FixedClock(NOON)), _ip_limit(2, trusted=["127.0.0.0/8"]):
        codes = [
            _chat(world.teacher, f"v{n}", **{"X-Forwarded-For": f"203.0.113.{n}"}) for n in range(3)
        ]
        again = _chat(world.teacher, "v9", **{"X-Forwarded-For": "203.0.113.0"})
        same = _chat(world.teacher, "v8", **{"X-Forwarded-For": "203.0.113.0"})
    assert codes == [200, 200, 200]  # 신뢰 프록시 뒤라 주소마다 따로 센다
    assert (again, same) == (200, 429)  # 같은 주소가 셋째
    with with_tenant(world.hanbit):
        keys = list(
            UsageCounter.objects.filter(rule_key="chat.ip.minute").values_list(
                "scope_key", flat=True
            )
        )
    assert all(key.startswith("ip:") and "203.0.113" not in key for key in keys)  # 주소 원문 없음
