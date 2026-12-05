"""입구 표(spec/modules/usage.md 「입구」) — 입구마다 성공·거부 시험.

`ENTRANCES` 가 입구 → (성공 시험, 거부 시험) 이다. 표(`spec/modules/usage.md`)에 구현으로 적힌
입구는 모두 여기 있어야 하고, 가리키는 시험이 실제로 있어야 한다. 아직 없는 입구는 `LATER` 가
어느 티켓에서 생기는지 적는다 — 그 티켓이 시험을 더하며 표에서 뺀다.
새 입구는 표와 이 파일에 먼저 더한다.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.usage import service
from sandcorp_kit.usage.errors import UsageLimitExceeded
from sandcorp_kit.usage.guard import usage_limited
from sandcorp_kit.usage.models import UsageBucket, UsageCounter
from sandcorp_kit.usage.rules import Rule
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

SPEC = Path(__file__).resolve().parents[3] / "spec" / "modules" / "usage.md"
HERE = Path(__file__).resolve().parent

# 입구 → (성공 시험, 거부 시험) — `파일::시험 이름`
ENTRANCES = {
    "HTTP 미들웨어 `UsageGuardMiddleware`": (
        "test_usage_http.py::test_middleware_passes_then_answers_429_with_retry_after_and_skips_the_view",
        "test_usage_http.py::test_middleware_reads_the_visitor_header_and_closes_without_it",
    ),
    "뷰 데코레이터 `@usage_limited(call_type, subject=, keys=)`": (
        "test_entrances.py::test_decorator_passes_until_the_limit_then_429",
        "test_usage_http.py::test_decorator_reads_subject_and_keys_from_the_request",
    ),
    "MCP 도구": (
        "test_usage_mcp.py::test_mcp_tool_passes_then_returns_a_usage_limit_error_result",
        "test_usage_mcp.py::test_mcp_tool_passes_then_returns_a_usage_limit_error_result",
    ),
    "`usage.check` 직접": (
        "test_entrances.py::test_check_passes_below_and_rejects_at_the_limit",
        "test_entrances.py::test_check_passes_below_and_rejects_at_the_limit",
    ),
    "`usage.record` 직접": (
        "test_entrances.py::test_record_succeeds_and_is_never_rejected",
        "test_entrances.py::test_record_succeeds_and_is_never_rejected",
    ),
    "값 쓰기 `set_limit`": (
        "test_usage_limits.py::test_human_with_manage_scope_writes_and_one_audit_row_remains",
        "test_usage_limits.py::test_machines_cannot_write_even_with_the_scope",
    ),
    "`PUT /kit/usage/limits/{규칙 key}`": (
        "test_usage_limits_http.py::test_put_writes_the_value_with_one_audit_row",
        "test_usage_limits_http.py::test_put_needs_the_manage_scope_and_a_login",
    ),
    "`kit_usage limit set`": (
        "test_usage_limits_http.py::test_command_set_writes_as_system_with_one_audit_row",
        "test_usage_limits_http.py::test_command_refusals_write_nothing",
    ),
    "`GET /kit/usage/summary`": (
        "test_usage_limits_http.py::test_summary_total_has_requests_cost_unpriced_and_krw",
        "test_usage_limits_http.py::test_summary_needs_the_read_scope_and_a_login",
    ),
    "`usage.reserve` 직접": (
        "test_usage_reservation.py::test_reserve_holds_every_matching_counter_without_touching_used",
        "test_usage_reservation.py::test_reserve_over_the_limit_is_rejected_and_leaves_nothing",
    ),
    "`usage.settle`·`release`·`expire`": (
        "test_usage_reservation.py::test_settle_moves_reserved_to_used_with_the_actual_values",
        "test_usage_reservation.py::test_settling_twice_is_a_noop_the_second_time",
    ),
    "주기 작업 `usage.expire`·`usage.prune`·`kit_usage expire`·`prune`": (
        "test_usage_reservation.py::test_the_expire_and_prune_jobs_are_registered_and_run_the_same_work",
        "test_usage_reservation.py::test_the_commands_sweep_one_tenant_or_all",
    ),
    "ai 호출 `ai.service.run`": (
        "../ai/test_ai_run.py::test_run_records_version_usage_cost",
        "../ai/test_ai_run.py::test_over_limit_calls_nothing",
    ),
    "`GET /kit/usage/limits`": (
        "test_usage_limits_http.py::test_limits_list_shows_values_sources_and_the_current_counter",
        "test_usage_limits_http.py::test_limits_list_needs_the_read_scope",
    ),
    "`kit_usage prices-diff`": (
        "test_usage_prices_diff.py::test_check_exits_1_only_when_there_is_a_difference",
        "test_usage_prices_diff.py::test_reports_missing_different_and_ours_only_without_touching_the_table",
    ),
    "`kit_usage recompute`": (
        "test_usage_recompute.py::test_apply_rewrites_cost_but_not_tokens_requests_estimates_or_counters",
        "test_usage_recompute.py::test_tenants_are_isolated_and_bad_dates_are_refused",
    ),
    "`GET /kit/usage/metrics`": (
        "test_usage_exporters.py::test_metrics_pull_renders_bucket_sums_without_subject_or_date",
        "test_usage_exporters.py::test_metrics_is_closed_without_the_scope_unbound_and_across_tenants",
    ),
    "`usage.import_buckets`": (
        "test_usage_import.py::test_import_marks_source_and_completeness",
        "test_usage_import.py::test_one_existing_key_cancels_the_whole_import",
    ),
}

# 입구 → 해당 없음인 이유(아직 생기지 않은 입구 — 지금은 없다)
LATER: dict[str, str] = {}

HTTP = Rule("chat.tenant.day", limit=2, entry="http", call_types=("chat",))
CALL = Rule("llm.tenant.day", limit=2, entry="call", call_types=("chat",))


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


def _record(tenant: Tenant) -> None:
    service.record(principal(tenant), call_type="chat", provider="fake", model="demo-small")


def _view() -> Callable[[], str]:
    @usage_limited("chat")
    def view() -> str:
        return "ok"

    return view


def test_decorator_passes_until_the_limit_then_429(hanbit: Tenant) -> None:
    view = _view()
    with usage_rules(HTTP), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        assert [view(), view()] == ["ok", "ok"]
        with pytest.raises(UsageLimitExceeded) as raised:
            view()
        counter = UsageCounter.objects.get()
    assert raised.value.status == 429
    assert raised.value.headers() == {"Retry-After": "43200"}
    assert raised.value.extra == {"rule": "chat.tenant.day", "window": "day"}
    assert counter.used == 2  # 거절된 시도는 한도를 쓰지 않는다


def test_decorator_does_not_call_the_view_when_over(hanbit: Tenant) -> None:
    calls: list[int] = []

    @usage_limited("chat")
    def view() -> None:
        calls.append(1)

    zero = Rule("chat.tenant.day", limit=0, entry="http")
    with usage_rules(zero), with_tenant(hanbit), pytest.raises(UsageLimitExceeded):
        view()
    assert calls == []


def test_decorator_rejects_async_functions() -> None:
    async def view() -> None: ...

    with pytest.raises(TypeError):
        usage_limited("chat")(view)


def test_decorator_ignores_other_call_types_and_call_entry_rules(hanbit: Tenant) -> None:
    other = usage_limited("other")(lambda: "ok")
    with usage_rules(HTTP, CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for _ in range(5):
            assert other() == "ok"
        assert UsageCounter.objects.count() == 0


def test_check_passes_below_and_rejects_at_the_limit(hanbit: Tenant) -> None:
    with usage_rules(CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        service.check(principal(hanbit), call_type="chat")
        _record(hanbit)
        _record(hanbit)
        with pytest.raises(UsageLimitExceeded) as raised:
            service.check(principal(hanbit), call_type="chat")
    assert raised.value.extra == {"rule": "llm.tenant.day", "window": "day"}


def test_record_succeeds_and_is_never_rejected(hanbit: Tenant) -> None:
    with usage_rules(CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        for _ in range(4):
            _record(hanbit)  # 한도 2 를 넘어도 던지지 않는다
        assert (UsageBucket.objects.get().requests, UsageCounter.objects.get().used) == (4, 4)


def test_entry_separation_http_rules_ignore_record_and_call_rules_ignore_decorator(
    hanbit: Tenant,
) -> None:
    """한 규칙은 한 입구에서만 센다 — 같은 `call_type` 이라도 입구가 다르면 서로 모른다."""
    view = _view()
    with usage_rules(HTTP, CALL), with_tenant(hanbit), use_clock(FixedClock(NOON)):
        view()
        _record(hanbit)
        _record(hanbit)
        used = {c.rule_key: c.used for c in UsageCounter.objects.all()}
    assert used == {"chat.tenant.day": 1, "llm.tenant.day": 2}


def test_not_applicable_entrances_are_named_in_the_spec() -> None:
    text = SPEC.read_text(encoding="utf-8")
    for entrance, reason in LATER.items():
        assert entrance in text, entrance
        assert reason in text, reason


def test_every_implemented_entrance_points_at_existing_tests() -> None:
    for entrance, tests in ENTRANCES.items():
        for ref in tests:
            name, test = ref.split("::")
            assert f"def {test}(" in (HERE / name).read_text(encoding="utf-8"), (entrance, ref)


def test_implemented_entrances_are_marked_in_the_spec_table() -> None:
    rows = [line for line in SPEC.read_text(encoding="utf-8").splitlines() if line.startswith("|")]
    implemented = {row.split("|")[1].strip() for row in rows if row.rstrip().endswith("| 구현 |")}
    assert implemented == set(ENTRANCES)
