"""한도 규칙 선언 — 코드(Registry)와 설정 합치기, 시작 점검 `kit_usage.E001`."""

from __future__ import annotations

import pytest
from django.core.checks import run_checks

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.ext.errors import RegistryConflict
from sandcorp_kit.core.ext.testing import isolated, unsealed
from sandcorp_kit.usage import rules
from sandcorp_kit.usage.rules import Rule, declare
from tests.usage_helpers import usage_rules

CODE = Rule("chat.tenant.day", limit=20, entry="http", call_types=("chat",))


def _messages() -> list[str]:
    return [m.msg for m in run_checks() if m.id == "kit_usage.E001"]


def test_demo_rules_are_declared_by_the_app() -> None:
    got = {r.key: (r.limit, r.entry, r.window, r.scope, r.measure, r.mode) for r in rules.rules()}
    assert got["chat.tenant.day"] == (20, "http", "day", "tenant", "requests", "hard")
    assert got["llm.tenant.day"] == (200, "call", "day", "tenant", "requests", "hard")
    assert _messages() == []


def test_entry_defaults_to_call_for_request_rules() -> None:
    assert Rule("a.b", limit=1).entry == "call"


def test_settings_override_a_code_rule_fieldwise() -> None:
    config = {"RULES": [{"key": "chat.tenant.day", "limit": 3}]}
    with usage_rules(CODE, config=config):
        [rule] = rules.rules()
    assert (rule.limit, rule.entry, rule.call_types) == (3, "http", ("chat",))


def test_settings_can_add_a_new_rule() -> None:
    config = {"RULES": [{"key": "x.tenant.day", "limit": 5, "call_types": ["x"]}]}
    with usage_rules(CODE, config=config):
        got = {r.key: r for r in rules.rules()}
    assert sorted(got) == ["chat.tenant.day", "x.tenant.day"]
    assert got["x.tenant.day"].entry == "call" and got["x.tenant.day"].call_types == ("x",)


def test_rules_are_ordered_by_key() -> None:
    zed = Rule("z.tenant.day", limit=1)
    with usage_rules(zed, CODE):
        assert [r.key for r in rules.rules()] == ["chat.tenant.day", "z.tenant.day"]


def test_same_key_declared_twice_with_other_values_conflicts() -> None:
    with isolated(), unsealed():
        declare("dup.tenant.day", limit=1)
        declare("dup.tenant.day", limit=1)  # 같은 값은 괜찮다
        with pytest.raises(RegistryConflict):
            declare("dup.tenant.day", limit=2)


@pytest.mark.parametrize(
    ("raw", "needle"),
    [
        ({"key": "Bad", "limit": 1}, "key"),
        ({"key": "nodot", "limit": 1}, "key"),
        ({"key": "a.b", "limit": -1}, "limit"),
        ({"key": "a.b", "limit": "7"}, "limit"),
        ({"key": "a.b", "limit": True}, "limit"),
        ({"key": "a.b", "limit": 1, "scope": "region"}, "scope"),
        ({"key": "a.b", "limit": 1, "measure": "bytes"}, "measure"),
        ({"key": "a.b", "limit": 1, "measure": "tokens", "entry": "http"}, "entry"),
        ({"key": "a.b", "limit": 1, "measure": "cost_usd", "window": "minute"}, "분 창"),
        ({"key": "a.b", "limit": 1, "window": "year"}, "window"),
        ({"key": "a.b", "limit": 1, "mode": "lenient"}, "mode"),
        ({"key": "a.b", "limit": 1, "scope": "key:Bad", "entry": "http"}, "키 이름"),
        ({"key": "a.b", "limit": 1, "scope": "key:visitor", "entry": "call"}, "key"),
        ({"key": "a.b", "limit": 1, "scope": "model", "entry": "http"}, "model"),
        ({"key": "a.b", "limit": 1, "entry": "cron"}, "entry"),
        ({"key": "a.b", "limit": 1, "extra": 1}, "extra"),
        ({"key": "a.b", "limit": 1, "call_types": []}, "call_types"),
        ({"key": "a.b", "limit": 1, "call_types": "chat"}, "call_types"),
        ({"key": "a.b", "limit": 1, "models": ["bad glob!"]}, "models"),
    ],
)
def test_bad_declaration_is_reported_as_e001(raw: dict[str, object], needle: str) -> None:
    with usage_rules(config={"RULES": [raw]}):
        messages = _messages()
        with pytest.raises(KitConfigError):
            rules.rules()
    assert len(messages) == 1 and needle in messages[0]


def test_setting_without_key_and_duplicate_keys_are_reported() -> None:
    config = {"RULES": [{"limit": 1}, {"key": "a.b", "limit": 1}, {"key": "a.b", "limit": 2}]}
    with usage_rules(config=config):
        messages = _messages()
    assert any("key 가 없다" in m for m in messages)
    assert any("겹친다" in m for m in messages)


def test_good_rules_pass_the_check() -> None:
    with usage_rules(CODE, Rule("llm.tenant.day", limit=0, models=("fake:*",))):
        assert _messages() == []
