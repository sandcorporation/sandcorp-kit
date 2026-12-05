"""입구 `GET /kit/usage/summary`·`GET`/`PUT /kit/usage/limits`·`kit_usage limit` — 성공·거부."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from typing import Any, cast

import pytest
from django.conf import settings
from django.core.checks import Error
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import service
from sandcorp_kit.usage.checks import check_display_rate
from sandcorp_kit.usage.models import UsageBucket, UsageCounter, UsageLimit
from sandcorp_kit.usage.service import Usage
from tests.people import login, member
from tests.usage_helpers import NOON, principal

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
SUMMARY = "/kit/usage/summary"
LIMITS = "/kit/usage/limits"
RULE = "chat.tenant.day"
NEXT_DAY = NOON + timedelta(days=1)


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def dasom() -> Tenant:
    return Tenant.objects.create(slug="dasom", name="다솜")


@pytest.fixture
def admin(hanbit: Tenant) -> Client:
    return login(member(hanbit, "admin", "admin"))  # 역할 admin — usage.read·usage.manage


@pytest.fixture
def teacher(hanbit: Tenant) -> Client:
    return login(member(hanbit, "teacher", "staff"))  # 역할 staff — usage.* 없음


def _usage(**changes: object) -> override_settings:
    kit = dict(settings.SANDCORP_KIT)
    kit["USAGE"] = {**cast(dict[str, object], kit["USAGE"]), **changes}
    return override_settings(SANDCORP_KIT=kit)


def _record(
    tenant: Tenant,
    at: datetime,
    *,
    call_type: str = "chat",
    model: str = "demo-small",
    times: int = 1,
) -> None:
    with use_clock(FixedClock(at)), with_tenant(tenant):
        for _ in range(times):
            service.record(
                principal(tenant),
                call_type=call_type,
                provider="fake",
                model=model,
                usage=Usage(input=100, output=50),  # fake:demo-small → 0.00105 USD
            )


def _put(client: Client, rule: str, body: object, headers: dict[str, str] = HANBIT) -> Any:
    return client.put(
        f"{LIMITS}/{rule}", data=body, content_type="application/json", headers=headers
    )


@pytest.fixture
def seeded(hanbit: Tenant, dasom: Tenant) -> None:
    _record(hanbit, NOON, times=2)
    _record(hanbit, NOON, call_type="summary.daily")
    _record(hanbit, NEXT_DAY)
    _record(hanbit, NEXT_DAY, model="mystery")  # 단가표에 없는 모델
    _record(dasom, NOON, times=7)  # 다른 테넌트 — 보이지 않는다


# --- GET /kit/usage/summary ------------------------------------------------------------------


def test_summary_total_has_requests_cost_unpriced_and_krw(seeded: None, admin: Client) -> None:
    got = admin.get(SUMMARY, headers=HANBIT)
    assert got.status_code == 200, got.content
    total = got.json()["total"]
    assert (total["requests"], total["unpriced_requests"]) == (5, 1)
    assert (total["input_tokens"], total["output_tokens"]) == (500, 250)
    assert Decimal(total["cost_usd"]) == Decimal("0.004200")  # 가격 있는 4건 — 모르는 모델은 0
    assert total["cost_krw"] == "6"  # 0.0042 × 1400 = 5.88 → 원 단위 반올림
    assert total["incomplete"] is False and "groups" not in got.json()


def test_summary_groups_by_purpose_model_and_date(seeded: None, admin: Client) -> None:
    by_purpose = admin.get(f"{SUMMARY}?group_by=call_type", headers=HANBIT).json()["groups"]
    assert {g["key"]["call_type"]: g["requests"] for g in by_purpose} == {
        "chat": 4,
        "summary.daily": 1,
    }
    by_model = admin.get(f"{SUMMARY}?group_by=model", headers=HANBIT).json()["groups"]
    models = {g["key"]["model"]: (g["requests"], g["unpriced_requests"]) for g in by_model}
    assert models == {"fake:demo-small": (4, 0), "fake:mystery": (1, 1)}
    by_date = admin.get(f"{SUMMARY}?group_by=date", headers=HANBIT).json()["groups"]
    assert [(g["key"]["date"], g["requests"]) for g in by_date] == [
        ("2026-03-10", 3),
        ("2026-03-11", 2),
    ]
    both = admin.get(f"{SUMMARY}?group_by=date,call_type", headers=HANBIT).json()["groups"]
    assert len(both) == 3 and all("cost_krw" in g for g in both)


def test_summary_filters_narrow_the_total(seeded: None, admin: Client) -> None:
    got = admin.get(f"{SUMMARY}?filter[date__gte]=2026-03-11", headers=HANBIT).json()
    assert got["total"]["requests"] == 2
    one = admin.get(f"{SUMMARY}?filter[call_type]=summary.daily", headers=HANBIT).json()
    assert one["total"]["requests"] == 1


def test_summary_marks_incomplete_when_an_imported_row_is_in_the_sum(
    seeded: None, admin: Client, hanbit: Tenant
) -> None:
    with with_tenant(hanbit):
        row = UsageBucket.objects.filter(call_type="summary.daily").get()
        UsageBucket._base_manager.filter(pk=row.pk).update(complete=False)
    got = admin.get(f"{SUMMARY}?group_by=call_type", headers=HANBIT).json()
    assert got["total"]["incomplete"] is True
    flags = {g["key"]["call_type"]: g["incomplete"] for g in got["groups"]}
    assert flags == {"chat": False, "summary.daily": True}


def test_summary_without_a_rate_has_no_krw_fields(seeded: None, admin: Client) -> None:
    with _usage(DISPLAY_KRW_PER_USD=None):
        got = admin.get(f"{SUMMARY}?group_by=date", headers=HANBIT).json()
    assert "cost_krw" not in got["total"] and all("cost_krw" not in g for g in got["groups"])


def test_summary_of_an_empty_tenant_is_zero(admin: Client) -> None:
    total = admin.get(SUMMARY, headers=HANBIT).json()["total"]
    assert (total["requests"], total["unpriced_requests"], total["cost_krw"]) == (0, 0, "0")
    assert Decimal(total["cost_usd"]) == 0


def test_summary_sees_only_its_own_tenant(seeded: None, dasom: Tenant) -> None:
    other = login(member(dasom, "dasom_admin", "admin"))
    assert other.get(SUMMARY, headers=DASOM).json()["total"]["requests"] == 7


@pytest.mark.parametrize(
    "query",
    ["group_by=nope", "group_by=date,date", "group_by=date&sort=date", "group_by=cost_usd"],
)
def test_summary_rejects_bad_group_by(seeded: None, admin: Client, query: str) -> None:
    got = admin.get(f"{SUMMARY}?{query}", headers=HANBIT)
    assert got.status_code == 400 and got.json()["error"] == "invalid_filter"


def test_summary_needs_the_read_scope_and_a_login(seeded: None, teacher: Client) -> None:
    refused = teacher.get(SUMMARY, headers=HANBIT)
    assert (refused.status_code, refused.json()["error"]) == (403, "insufficient_scope")
    assert Client().get(SUMMARY, headers=HANBIT).status_code == 401


def test_summary_is_get_only(admin: Client) -> None:
    assert admin.post(SUMMARY, headers=HANBIT).status_code == 405


# --- GET /kit/usage/limits -------------------------------------------------------------------


def test_limits_list_shows_values_sources_and_the_current_counter(admin: Client) -> None:
    with use_clock(FixedClock(NOON)):
        admin.post("/api/chat", headers={**HANBIT, "X-Visitor-Id": "v1"})
        got = admin.get(LIMITS, headers=HANBIT)
    assert got.status_code == 200, got.content
    rules = {row["rule"]: row for row in got.json()["data"]}
    day = rules[RULE]
    assert (day["limit"], day["mode"], day["enabled"], day["source"], day["version"]) == (
        20,
        "hard",
        True,
        "default",
        0,
    )
    assert (day["scope"], day["measure"], day["window"], day["entry"]) == (
        "tenant",
        "requests",
        "day",
        "http",
    )
    counters = {c["rule"]: c for c in got.json()["counters"]}
    assert counters[RULE]["used"] == 1 and counters[RULE]["window_key"] == "2026-03-10"
    assert "chat.visitor.minute" not in counters  # 테넌트 범위가 아닌 규칙은 카운터를 내지 않는다


def test_limits_list_shows_the_tenant_value_after_a_put(admin: Client) -> None:
    assert _put(admin, RULE, {"limit": 33, "reason": "시험"}).status_code == 200
    row = {r["rule"]: r for r in admin.get(LIMITS, headers=HANBIT).json()["data"]}[RULE]
    assert (row["limit"], row["source"], row["version"]) == (33, "tenant", 1)


def test_limits_list_needs_the_read_scope(teacher: Client) -> None:
    assert teacher.get(LIMITS, headers=HANBIT).status_code == 403
    assert Client().get(LIMITS, headers=HANBIT).status_code == 401


def test_limits_list_does_not_show_another_tenants_value(admin: Client, dasom: Tenant) -> None:
    other = login(member(dasom, "dasom_admin", "admin"))
    assert _put(other, RULE, {"limit": 77, "reason": "다솜"}, DASOM).status_code == 200
    row = {r["rule"]: r for r in admin.get(LIMITS, headers=HANBIT).json()["data"]}[RULE]
    assert (row["limit"], row["source"]) == (20, "default")


# --- PUT /kit/usage/limits/{rule} ------------------------------------------------------------


def test_put_writes_the_value_with_one_audit_row(admin: Client, hanbit: Tenant) -> None:
    got = _put(admin, RULE, {"limit": 50, "reason": "봄 학기 특강"})
    assert got.status_code == 200, got.content
    body = got.json()
    assert (body["rule"], body["limit"], body["mode"], body["enabled"], body["version"]) == (
        RULE,
        50,
        "hard",
        True,
        1,
    )
    with with_tenant(hanbit):
        assert UsageLimit.objects.get().limit == 50
        [audit] = AuditEvent.objects.filter(action="usage.limit.changed")
    assert audit.changes["limit"] == [20, 50] and audit.via == "web"
    assert audit.actor_sub != "" and audit.meta["reason"] == "봄 학기 특강"


def test_put_takes_effect_on_the_next_chat_call(admin: Client, teacher: Client) -> None:
    visitor = {**HANBIT, "X-Visitor-Id": "v1"}
    with use_clock(FixedClock(NOON)), _usage(RULES=[{"key": RULE, "limit": 1}]):
        assert teacher.post("/api/chat", headers=visitor).status_code == 200
        assert teacher.post("/api/chat", headers=visitor).status_code == 429
        assert _put(admin, RULE, {"limit": 3, "reason": "올림"}).status_code == 200
        assert teacher.post("/api/chat", headers=visitor).status_code == 200


def test_put_with_a_stale_version_is_409(admin: Client) -> None:
    assert _put(admin, RULE, {"limit": 5, "reason": "a"}).status_code == 200
    assert _put(admin, RULE, {"limit": 6, "reason": "b", "version": 1}).status_code == 200
    stale = _put(admin, RULE, {"limit": 7, "reason": "c", "version": 1})
    assert (stale.status_code, stale.json()["error"]) == (409, "usage_limit_conflict")


def test_put_mode_and_enabled(admin: Client) -> None:
    got = _put(admin, RULE, {"limit": 5, "mode": "soft", "enabled": False, "reason": "끔"})
    assert got.status_code == 200
    assert (got.json()["mode"], got.json()["enabled"]) == ("soft", False)


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"reason": "x"}, "limit"),
        ({"limit": "9", "reason": "x"}, "limit"),
        ({"limit": True, "reason": "x"}, "limit"),
        ({"limit": -1, "reason": "x"}, "limit"),
        ({"limit": 1, "mode": "loud", "reason": "x"}, "mode"),
        ({"limit": 1, "mode": 3, "reason": "x"}, "mode"),
        ({"limit": 1, "enabled": "no", "reason": "x"}, "enabled"),
        ({"limit": 1}, "reason"),
        ({"limit": 1, "reason": " "}, "reason"),
        ({"limit": 1, "reason": "x", "version": "1"}, "version"),
        ({"limit": 1, "reason": "x", "tenant": "dasom"}, "tenant"),
    ],
)
def test_put_rejects_bad_bodies_and_writes_nothing(
    admin: Client, hanbit: Tenant, body: dict[str, object], field: str
) -> None:
    got = _put(admin, RULE, body)
    assert (got.status_code, got.json()["error"]) == (400, "invalid_args")
    assert field in got.json()["fields"]
    with with_tenant(hanbit):
        assert UsageLimit.objects.count() == 0


def test_put_rejects_a_body_that_is_not_a_json_object(admin: Client) -> None:
    assert _put(admin, RULE, "[1]").status_code == 400
    broken = admin.put(
        f"{LIMITS}/{RULE}", data="{nope", content_type="application/json", headers=HANBIT
    )
    assert broken.status_code == 400


def test_put_unknown_rule_is_400(admin: Client) -> None:
    got = _put(admin, "nope.tenant.day", {"limit": 1, "reason": "x"})
    assert (got.status_code, got.json()["error"]) == (400, "unknown_rule")


def test_put_needs_the_manage_scope_and_a_login(teacher: Client, hanbit: Tenant) -> None:
    refused = _put(teacher, RULE, {"limit": 999, "reason": "올려 주세요"})
    assert (refused.status_code, refused.json()["error"]) == (403, "insufficient_scope")
    assert _put(Client(), RULE, {"limit": 1, "reason": "x"}).status_code == 401
    assert _put(Client(), RULE, {"nope": 1}).status_code == 401  # 로그인이 본문보다 먼저(#302)
    with with_tenant(hanbit):
        assert UsageLimit.objects.count() == 0


def test_put_refuses_a_member_of_another_tenant(dasom: Tenant, hanbit: Tenant) -> None:
    stranger = login(member(dasom, "dasom_admin", "admin"))
    got = _put(stranger, RULE, {"limit": 1, "reason": "x"}, HANBIT)  # 한빛 헤더에 다솜 회원
    assert got.status_code == 403
    with with_tenant(hanbit):
        assert UsageLimit.objects.count() == 0


def test_put_other_methods_are_405(admin: Client) -> None:
    assert admin.post(f"{LIMITS}/{RULE}", headers=HANBIT).status_code == 405


# --- kit_usage limit ---------------------------------------------------------------------------


def _command(*args: str) -> str:
    out = StringIO()
    call_command("kit_usage", "limit", *args, stdout=out)
    return out.getvalue()


def test_command_set_writes_as_system_with_one_audit_row(hanbit: Tenant) -> None:
    out = _command("set", RULE, "--tenant", "hanbit", "--limit", "9", "--reason", "운영 조정")
    assert out.strip() == f"{RULE} limit=9 hard on v1"
    with with_tenant(hanbit):
        row = UsageLimit.objects.get()
        [audit] = AuditEvent.objects.filter(action="usage.limit.changed")
    assert (row.limit, row.version) == (9, 1)
    assert (audit.actor_kind, audit.via, audit.meta["reason"]) == ("system", "cli", "운영 조정")


def test_command_set_can_switch_mode_and_disable(hanbit: Tenant) -> None:
    out = _command(
        "set", RULE, "--tenant", "hanbit", "--limit", "9", "--mode", "soft", "--disable",
        "--reason", "끔",
    )  # fmt: skip
    assert out.strip() == f"{RULE} limit=9 soft off v1"


def test_command_list_shows_value_and_source(hanbit: Tenant, dasom: Tenant) -> None:
    _command("set", RULE, "--tenant", "hanbit", "--limit", "9", "--reason", "x")
    lines = _command("list", "--tenant", "hanbit").splitlines()
    mine = next(line for line in lines if line.startswith(RULE))
    assert "limit=9" in mine and "(tenant)" in mine and "v1" in mine
    other = next(
        line for line in _command("list", "--tenant", "dasom").splitlines() if RULE in line
    )
    assert "limit=20" in other and "(default)" in other


@pytest.mark.parametrize(
    "args",
    [
        ("set", RULE, "--tenant", "hanbit", "--reason", "x"),  # 값 없음
        ("set", "--tenant", "hanbit", "--limit", "1", "--reason", "x"),  # 규칙 없음
        ("set", RULE, "--tenant", "nowhere", "--limit", "1", "--reason", "x"),  # 모르는 테넌트
        ("set", "nope.tenant.day", "--tenant", "hanbit", "--limit", "1", "--reason", "x"),
        ("set", RULE, "--tenant", "hanbit", "--limit", "1"),  # 까닭 없음
        ("set", RULE, "--tenant", "hanbit", "--limit", "-3", "--reason", "x"),
    ],
)
def test_command_refusals_write_nothing(hanbit: Tenant, args: tuple[str, ...]) -> None:
    with pytest.raises(CommandError):
        _command(*args)
    with with_tenant(hanbit):
        assert UsageLimit.objects.count() == 0


# --- 시작 점검 E004 ----------------------------------------------------------------------------


def _e004() -> list[str]:
    return [str(m.id) for m in check_display_rate(None) if isinstance(m, Error)]


@pytest.mark.parametrize("value", [0, -1, "abc", "nan", "inf", True, [1400]])
def test_bad_display_rate_is_e004(value: object) -> None:
    with _usage(DISPLAY_KRW_PER_USD=value):
        assert _e004() == ["kit_usage.E004"]


@pytest.mark.parametrize("value", [1400, "1350.5", 1400.0])
def test_good_or_missing_display_rate_passes(value: object) -> None:
    with _usage(DISPLAY_KRW_PER_USD=value):
        assert _e004() == []
    kit = dict(settings.SANDCORP_KIT)
    usage = dict(cast(dict[str, object], kit["USAGE"]))
    usage.pop("DISPLAY_KRW_PER_USD", None)
    kit["USAGE"] = usage
    with override_settings(SANDCORP_KIT=kit):
        assert _e004() == []


def test_counters_are_not_touched_by_reading(hanbit: Tenant, admin: Client) -> None:
    admin.get(LIMITS, headers=HANBIT)
    admin.get(SUMMARY, headers=HANBIT)
    with with_tenant(hanbit):
        assert UsageCounter.objects.count() == 0
