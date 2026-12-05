"""테넌트별 한도 값 `set_limit` — 읽기 순서·권한·감사·낙관 잠금·검사·신호·soft 경보."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.ops import system_principal, trusted_entry
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.usage import counters, limits, service
from sandcorp_kit.usage.errors import LimitConflict, UnknownRule, UsageLimitExceeded
from sandcorp_kit.usage.models import UsageCounter, UsageLimit
from sandcorp_kit.usage.rules import ENTRY_HTTP, Rule, applied
from sandcorp_kit.usage.signals import limit_changed, limit_warned
from tests.usage_helpers import NOON, principal, usage_rules

pytestmark = pytest.mark.django_db

DAY = Rule("chat.tenant.day", limit=2, entry="http", call_types=("chat",))
CALL = Rule("llm.tenant.day", limit=3, entry="call", mode="soft")
MANAGE = frozenset({"usage.manage"})


def human(tenant: Tenant, *scopes: str, via: str = "web", kind: str = "user") -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub="admin",
        kind=kind,  # type: ignore[arg-type]
        via=via,  # type: ignore[arg-type]
        user_id="admin",
        tenant_id=tenant.pk,
        scopes=frozenset(scopes),
    )


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def dasom() -> Tenant:
    return Tenant.objects.create(slug="dasom", name="다솜")


@contextmanager
def received(signal: Any) -> Iterator[list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def receiver(sender: object, **kwargs: Any) -> None:
        seen.append(kwargs)

    signal.connect(receiver)
    try:
        yield seen
    finally:
        signal.disconnect(receiver)


def _set(tenant: Tenant, value: int, **kwargs: Any) -> UsageLimit:
    who = human(tenant, "usage.manage")
    with with_tenant(tenant):
        return limits.set_limit(who, "chat.tenant.day", limit=value, reason="시험", **kwargs)


def _count(tenant: Tenant | None = None) -> int:
    rows = UsageLimit._base_manager.all()  # 테넌트 문맥 밖에서 센다
    return (rows if tenant is None else rows.filter(tenant=tenant)).count()


def _audits() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=limits.ACTION))


# --- 읽기 순서 ------------------------------------------------------------------------------


def test_read_order_tenant_row_then_config_then_code(hanbit: Tenant) -> None:
    with with_tenant(hanbit):
        with usage_rules(DAY):
            assert [(a.rule.limit, a.source) for a in applied()] == [(2, "default")]  # 코드
        config = {"RULES": [{"key": "chat.tenant.day", "limit": 5}]}
        with usage_rules(DAY, config=config):
            assert [(a.rule.limit, a.source) for a in applied()] == [(5, "default")]  # 설정
    with usage_rules(DAY, config=config):
        _set(hanbit, 9)
        with with_tenant(hanbit):
            [entry] = applied()
    assert (entry.rule.limit, entry.source, entry.version) == (9, "tenant", 1)  # 테넌트 행


def test_one_tenants_value_never_reaches_another(hanbit: Tenant, dasom: Tenant) -> None:
    with usage_rules(DAY):
        _set(hanbit, 50)
        with with_tenant(dasom):
            [entry] = applied()
    assert (entry.rule.limit, entry.source) == (2, "default")


def test_raised_for_a_passes_and_b_still_429_from_the_next_call(
    hanbit: Tenant, dasom: Tenant
) -> None:
    with usage_rules(DAY), use_clock(FixedClock(NOON)):
        for tenant in (hanbit, dasom):
            with with_tenant(tenant):
                counters.consume(ENTRY_HTTP, "chat")
                counters.consume(ENTRY_HTTP, "chat")
                with pytest.raises(UsageLimitExceeded):
                    counters.consume(ENTRY_HTTP, "chat")
        _set(hanbit, 4)
        with with_tenant(hanbit):
            counters.consume(ENTRY_HTTP, "chat")  # 다음 호출부터 통과
            counters.consume(ENTRY_HTTP, "chat")
            with pytest.raises(UsageLimitExceeded):
                counters.consume(ENTRY_HTTP, "chat")
        with with_tenant(dasom), pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")  # 다솜은 그대로 429


def test_lowering_applies_at_once_and_keeps_the_count(hanbit: Tenant) -> None:
    with usage_rules(DAY), use_clock(FixedClock(NOON)):
        with with_tenant(hanbit):
            counters.consume(ENTRY_HTTP, "chat")
        _set(hanbit, 1)
        with with_tenant(hanbit), pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")


def test_disabled_rule_does_not_count_or_block(hanbit: Tenant) -> None:
    with usage_rules(DAY), use_clock(FixedClock(NOON)):
        _set(hanbit, 0, enabled=False)
        with with_tenant(hanbit):
            for _ in range(5):
                counters.consume(ENTRY_HTTP, "chat")
            assert UsageCounter.objects.count() == 0
            [entry] = applied()
    assert entry.enabled is False


def test_mode_override_makes_a_hard_rule_soft(hanbit: Tenant) -> None:
    with usage_rules(DAY), use_clock(FixedClock(NOON)):
        _set(hanbit, 1, mode="soft")
        with with_tenant(hanbit):
            for _ in range(3):
                counters.consume(ENTRY_HTTP, "chat")  # 막지 않는다
            assert UsageCounter.objects.get().used == 3


def test_mode_is_kept_when_omitted(hanbit: Tenant) -> None:
    with usage_rules(CALL):
        who = human(hanbit, "usage.manage")
        with with_tenant(hanbit):
            row = limits.set_limit(who, "llm.tenant.day", limit=9, reason="시험")
    assert (row.limit, row.mode) == (9, "soft")


# --- 권한 -----------------------------------------------------------------------------------


def test_human_with_manage_scope_writes_and_one_audit_row_remains(hanbit: Tenant) -> None:
    with usage_rules(DAY):
        row = _set(hanbit, 7)
    [audit] = _audits()
    assert (row.limit, row.version, row.tenant_id) == (7, 1, hanbit.pk)
    assert (audit.actor_sub, audit.via, audit.tenant_id) == ("admin", "web", hanbit.pk)
    assert audit.changes == {
        "limit": [2, 7],
        "mode": ["hard", "hard"],
        "enabled": [True, True],
    }
    assert audit.meta["rule"] == "chat.tenant.day" and audit.meta["reason"] == "시험"
    assert audit.target_type == "kit_usage.UsageLimit" and audit.target_id == str(row.pk)


def test_oauth_human_via_api_may_write(hanbit: Tenant) -> None:
    with usage_rules(DAY), with_tenant(hanbit):
        row = limits.set_limit(
            human(hanbit, "usage.manage", via="api"), "chat.tenant.day", limit=3, reason="x"
        )
    assert row.limit == 3 and _audits()[0].via == "api"


def test_missing_scope_is_insufficient_scope(hanbit: Tenant) -> None:
    from sandcorp_kit.core.errors import KitError

    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(KitError) as raised:
        limits.set_limit(human(hanbit, "usage.read"), "chat.tenant.day", limit=3, reason="x")
    assert raised.value.code == "insufficient_scope" and raised.value.status == 403
    assert _count() == 0 and _audits() == []


@pytest.mark.parametrize(
    ("kind", "via"),
    [
        ("ai", "ai"),
        ("user", "mcp"),
        ("ai", "mcp"),
        ("job", "job"),
        ("user", "job"),
        ("client", "api"),
        ("system", "job"),
    ],
)
def test_machines_cannot_write_even_with_the_scope(hanbit: Tenant, kind: str, via: str) -> None:
    who = human(hanbit, "usage.manage", "usage.*", kind=kind, via=via)
    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(NotPermitted):
        limits.set_limit(who, "chat.tenant.day", limit=99, reason="올려 주세요")
    assert _count() == 0 and _audits() == []


def test_system_principal_without_the_trusted_entry_cannot_write(hanbit: Tenant) -> None:
    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(NotPermitted):
        limits.set_limit(
            system_principal("cli:kit_usage", "cli"), "chat.tenant.day", limit=9, reason="x"
        )


def test_system_principal_with_the_trusted_entry_writes_via_cli(hanbit: Tenant) -> None:
    with usage_rules(DAY), with_tenant(hanbit):
        row = limits.set_limit(
            system_principal("cli:kit_usage", "cli"),
            "chat.tenant.day",
            limit=9,
            reason="운영",
            entry=trusted_entry("cli"),
        )
    assert row.limit == 9 and _audits()[0].via == "cli"


def test_trusted_entry_does_not_lift_a_non_system_principal(hanbit: Tenant) -> None:
    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(NotPermitted):
        limits.set_limit(
            human(hanbit, "usage.manage", kind="ai", via="ai"),
            "chat.tenant.day",
            limit=9,
            reason="x",
            entry=trusted_entry("cli"),
        )


def test_principal_of_another_tenant_cannot_write(hanbit: Tenant, dasom: Tenant) -> None:
    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(NotPermitted):
        limits.set_limit(human(dasom, "usage.manage"), "chat.tenant.day", limit=9, reason="x")
    assert _count() == 0


# --- 감사·버전·신호 -------------------------------------------------------------------------


def test_audit_failure_rolls_the_value_back(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("감사 표가 깨졌다")

    monkeypatch.setattr(limits, "record_change", broken)
    with usage_rules(DAY), pytest.raises(RuntimeError):
        _set(hanbit, 7)
    assert _count() == 0


def test_version_increments_and_each_change_is_one_audit_row(hanbit: Tenant) -> None:
    with usage_rules(DAY):
        first = _set(hanbit, 3)
        second = _set(hanbit, 4)
        third = _set(hanbit, 5)
    assert (first.pk, second.pk, third.pk) == (first.pk,) * 3
    assert (first.version, second.version, third.version) == (1, 2, 3)
    # 감사 표에는 정렬이 없다 — 행 순서(ULID 가 한 ms 안에서 섞인다)에 기대지 않고 값으로 맞춘다
    assert sorted(a.changes["limit"] for a in _audits()) == [[2, 3], [3, 4], [4, 5]]


def test_same_values_write_nothing_and_send_nothing(hanbit: Tenant) -> None:
    with usage_rules(DAY), received(limit_changed) as seen:
        _set(hanbit, 3)
        again = _set(hanbit, 3)
    assert again.version == 1 and len(_audits()) == 1 and len(seen) == 1


def test_stale_version_is_a_409_conflict_and_changes_nothing(hanbit: Tenant) -> None:
    with usage_rules(DAY):
        _set(hanbit, 3)
        _set(hanbit, 4)  # 판 2
        with pytest.raises(LimitConflict) as raised:
            _set(hanbit, 8, version=1)
        ok = _set(hanbit, 8, version=2)
    assert (raised.value.status, raised.value.code) == (409, "usage_limit_conflict")
    assert ok.version == 3 and len(_audits()) == 3


def test_first_write_accepts_version_none_or_zero_only(hanbit: Tenant, dasom: Tenant) -> None:
    with usage_rules(DAY):
        assert _set(hanbit, 3, version=0).version == 1
        with pytest.raises(LimitConflict):
            _set(dasom, 3, version=1)
    assert _count(dasom) == 0


def test_signal_carries_before_after_version_and_actor(hanbit: Tenant) -> None:
    with usage_rules(DAY), received(limit_changed) as seen:
        _set(hanbit, 6)
    [event] = seen
    assert event["tenant_id"] == str(hanbit.pk) and event["rule"] == "chat.tenant.day"
    assert event["before"] == {"limit": 2, "mode": "hard", "enabled": True}
    assert event["after"] == {"limit": 6, "mode": "hard", "enabled": True}
    assert (event["version"], event["by"]) == (1, "admin")


# --- 입력 검사 ------------------------------------------------------------------------------


def test_unknown_rule_is_rejected(hanbit: Tenant) -> None:
    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(UnknownRule) as raised:
        limits.set_limit(human(hanbit, "usage.manage"), "nope.tenant.day", limit=1, reason="x")
    assert (raised.value.status, raised.value.code) == (400, "unknown_rule")


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"limit": -1, "reason": "x"}, "limit"),
        ({"limit": True, "reason": "x"}, "limit"),
        ({"limit": "9", "reason": "x"}, "limit"),
        ({"limit": 1, "mode": "loud", "reason": "x"}, "mode"),
        ({"limit": 1, "enabled": "yes", "reason": "x"}, "enabled"),
        ({"limit": 1, "reason": ""}, "reason"),
        ({"limit": 1, "reason": "   "}, "reason"),
        ({"limit": 1, "reason": "가" * 201}, "reason"),
    ],
)
def test_bad_values_are_invalid_args_and_write_nothing(
    hanbit: Tenant, kwargs: dict[str, Any], field: str
) -> None:
    with usage_rules(DAY), with_tenant(hanbit), pytest.raises(InvalidArgs) as raised:
        limits.set_limit(human(hanbit, "usage.manage"), "chat.tenant.day", **kwargs)
    assert field in raised.value.fields
    assert _count() == 0 and _audits() == []


def test_zero_limit_is_allowed(hanbit: Tenant) -> None:
    with usage_rules(DAY):
        assert _set(hanbit, 0).limit == 0


# --- soft 경보(DB 길) -----------------------------------------------------------------------

SOFT = Rule("chat.tenant.day", limit=2, entry="http", mode="soft")


def test_soft_db_alert_comes_once_per_window_and_never_blocks(hanbit: Tenant) -> None:
    with (
        usage_rules(SOFT),
        use_clock(FixedClock(NOON)),
        with_tenant(hanbit),
        received(limit_warned) as seen,
    ):
        for _ in range(6):
            counters.consume(ENTRY_HTTP, "chat")
        assert UsageCounter.objects.get().used == 6
    [event] = seen
    assert event["rule"] == "chat.tenant.day" and event["tenant_id"] == hanbit.pk
    assert event["window"] == "day"


def test_soft_db_alert_is_not_sent_at_the_limit_only_beyond_it(hanbit: Tenant) -> None:
    with (
        usage_rules(SOFT),
        use_clock(FixedClock(NOON)),
        with_tenant(hanbit),
        received(limit_warned) as seen,
    ):
        counters.consume(ENTRY_HTTP, "chat")
        counters.consume(ENTRY_HTTP, "chat")
        assert seen == []
        counters.consume(ENTRY_HTTP, "chat")
    assert len(seen) == 1


def test_soft_db_alert_comes_again_in_the_next_window(hanbit: Tenant) -> None:
    with usage_rules(SOFT), with_tenant(hanbit), received(limit_warned) as seen:
        for day in (0, 1):
            with use_clock(FixedClock(NOON + timedelta(days=day))):
                for _ in range(4):
                    counters.consume(ENTRY_HTTP, "chat")
    assert [e["window_key"] for e in seen] == sorted({e["window_key"] for e in seen})
    assert len(seen) == 2


def test_soft_db_alert_on_record_path(hanbit: Tenant) -> None:
    rule = Rule("llm.tenant.day", limit=1, entry="call", mode="soft")
    with (
        usage_rules(rule),
        use_clock(FixedClock(NOON)),
        with_tenant(hanbit),
        received(limit_warned) as seen,
    ):
        for _ in range(3):
            service.record(principal(hanbit), call_type="chat", provider="fake", model="m")
    assert len(seen) == 1 and seen[0]["rule"] == "llm.tenant.day"


def test_hard_rule_sends_no_alert(hanbit: Tenant) -> None:
    with (
        usage_rules(DAY),
        use_clock(FixedClock(NOON)),
        with_tenant(hanbit),
        received(limit_warned) as seen,
    ):
        counters.consume(ENTRY_HTTP, "chat")
        counters.consume(ENTRY_HTTP, "chat")
        with pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")
    assert seen == []


def test_call_rolled_back_by_a_hard_rule_sends_no_soft_alert(hanbit: Tenant) -> None:
    hard = Rule("a.tenant.day", limit=1, entry="http")
    soft = Rule("b.tenant.day", limit=1, entry="http", mode="soft")
    with usage_rules(hard, soft), use_clock(FixedClock(NOON)), with_tenant(hanbit):
        counters.consume(ENTRY_HTTP, "chat")
        with received(limit_warned) as seen, pytest.raises(UsageLimitExceeded):
            counters.consume(ENTRY_HTTP, "chat")  # soft 가 한도를 넘겼지만 통째로 롤백
    assert seen == []
    with with_tenant(hanbit):
        assert UsageCounter.objects.get(rule_key="b.tenant.day").warned_at is None


def test_soft_alert_is_per_tenant(hanbit: Tenant, dasom: Tenant) -> None:
    with usage_rules(SOFT), use_clock(FixedClock(NOON)), received(limit_warned) as seen:
        for tenant in (hanbit, dasom):
            with with_tenant(tenant):
                for _ in range(3):
                    counters.consume(ENTRY_HTTP, "chat")
    assert sorted(str(e["tenant_id"]) for e in seen) == sorted([str(hanbit.pk), str(dasom.pk)])


def test_lowering_a_soft_limit_alerts_when_the_count_is_already_over(hanbit: Tenant) -> None:
    with usage_rules(SOFT), use_clock(FixedClock(NOON)):
        with with_tenant(hanbit):
            for _ in range(2):
                counters.consume(ENTRY_HTTP, "chat")
        _set(hanbit, 1)
        with with_tenant(hanbit), received(limit_warned) as seen:
            counters.consume(ENTRY_HTTP, "chat")
    assert len(seen) == 1


def test_an_omitted_mode_is_read_from_the_locked_row_not_from_before_the_lock(
    hanbit: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """다른 관리자가 잠금 전에 hard 로 바꾸면(결정적 겹침) 모드를 생략한 변경이 hard 를 지킨다."""
    other = human(hanbit, "usage.manage")
    real = limits.effective
    flipped: list[bool] = []

    def effective_then_other_admin_flips_to_hard(rule_key: str) -> Any:
        found = real(rule_key)  # 이 호출이 읽은 모드는 soft(코드 값)다
        if not flipped:
            flipped.append(True)
            limits.set_limit(other, rule_key, limit=3, mode="hard", reason="다른 관리자")
        return found

    with usage_rules(CALL), with_tenant(hanbit):
        monkeypatch.setattr(limits, "effective", effective_then_other_admin_flips_to_hard)
        row = limits.set_limit(other, "llm.tenant.day", limit=7, reason="한도만")
        assert (row.limit, row.mode) == (7, "hard")
        assert UsageLimit.objects.get(rule_key="llm.tenant.day").mode == "hard"
