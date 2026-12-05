"""privacy 입구 — AI 입력·MCP 미리보기·시스템 점검·주기 작업·정책 설치(없으면 그대로)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from booking.models import Student
from django.conf import settings
from django.core.checks import run_checks
from django.test import override_settings

from sandcorp_kit.ai import prompts, service
from sandcorp_kit.ai.providers import FakeProvider
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.fields import FieldRule, install_pii_policy, pii_policy
from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.jobs.registry import get as registered
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog
from sandcorp_kit.privacy.policy import POLICY
from sandcorp_kit.privacy.reveal import reveal

WHO = Principal(iss="kit", sub="u1", kind="user", via="web", user_id="1")
ADMIN = Principal(
    iss="kit",
    sub="u2",
    kind="user",
    via="web",
    user_id="2",
    scopes=frozenset({"student.read", "student.read_contact", "privacy.reveal"}),
)

prompts.default_prompt(
    "privacy.note", template="{{ note }} / {{ phone }}", params={"max_tokens": 50}
)


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant), use_clock(FixedClock(datetime(2026, 3, 10, 1, 0, tzinfo=UTC))):
        yield tenant


def test_policy_is_installed_by_the_app() -> None:
    assert pii_policy() is POLICY


def test_ai_input_and_stored_text_are_scrubbed(tenant: Tenant) -> None:
    ai = {"ROUTES": {"privacy.note": ["fake:main"]}, "STORE_INPUT": True}
    usage = {
        **cast(dict[str, Any], settings.SANDCORP_KIT["USAGE"]),
        "PRICES": {"fake:main": {"input": 3, "output": 15}},
    }
    fake = FakeProvider()
    with (
        override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AI": ai, "USAGE": usage}),
        llm_provider.override({"fake": fake}),
    ):
        run = service.run(
            WHO,
            "privacy.note",
            variables={
                "note": "연락처 010-9999-1111 / 메일 hong@example.com",
                "phone": "010-1234-5678",
            },
        )
    for raw in ("010-9999-1111", "hong@example.com", "010-1234-5678"):
        assert raw not in run.input_text, raw
    assert "010-****-1111" in run.input_text and "010-****-5678" in run.input_text
    sent = repr(fake.__dict__)
    assert "010-1234-5678" not in sent and "hong@example.com" not in sent


def test_ai_input_is_untouched_when_the_policy_is_not_installed(tenant: Tenant) -> None:
    previous = pii_policy()
    install_pii_policy(None)
    try:
        ai = {"ROUTES": {"privacy.note": ["fake:main"]}, "STORE_INPUT": True}
        usage = {
            **cast(dict[str, Any], settings.SANDCORP_KIT["USAGE"]),
            "PRICES": {"fake:main": {"input": 3, "output": 15}},
        }
        with (
            override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AI": ai, "USAGE": usage}),
            llm_provider.override({"fake": FakeProvider()}),
        ):
            run = service.run(
                WHO, "privacy.note", variables={"note": "n", "phone": "010-1234-5678"}
            )
        assert "010-1234-5678" in run.input_text
    finally:
        install_pii_policy(previous)


def test_reveal_emits_event_and_unknown_field_is_rejected(tenant: Tenant) -> None:
    student = Student.objects.create(name="김가람", phone="010-1234-5678")
    admin = replace(ADMIN, tenant_id=tenant.pk)
    got = reveal(admin, student, ["phone"], reason="확인")
    assert got == {"phone": "010-1234-5678"}
    assert AccessLog.objects.filter(action="reveal").count() == 1
    with pytest.raises(Exception) as caught:
        reveal(admin, student, [], reason="x")
    assert getattr(caught.value, "code", "") == "invalid_args"
    # 스코프 없는 주체 — 접속기록을 남기지 않고 막힌다
    with pytest.raises(Exception) as denied:
        reveal(replace(WHO, tenant_id=tenant.pk), student, ["phone"], reason="x")
    assert getattr(denied.value, "code", "") == "insufficient_scope"
    assert AccessLog.objects.count() == 1


def test_mcp_update_preview_shows_masked_current_value(tenant: Tenant) -> None:
    from types import SimpleNamespace

    from sandcorp_kit.mcp.registry import ToolContext
    from sandcorp_kit.mcp.toolset import ModelToolset

    student = Student.objects.create(name="김가람", phone="010-1234-5678")
    service_stub = SimpleNamespace(update=lambda principal, pk, values: Student.objects.get(pk=pk))
    toolset = ModelToolset(
        Student,
        ListSpec(Student, fields=["id", "name", "phone"]),
        scopes={"read": "student.read", "write": "student.update"},
        write_fields=["name", "phone"],
        service=service_stub,
    )
    update = next(t for t in toolset.tools() if t.name == "update_student")
    principal = Principal(
        iss="kit",
        sub="u3",
        kind="user",
        via="web",
        user_id="3",
        scopes=frozenset({"student.read", "student.update", "student.read_contact"}),
    )
    ctx = ToolContext(principal, tenant, FixedClock(datetime(2026, 3, 1, tzinfo=UTC)), "r1")
    assert update.preview is not None
    shown = update.preview(ctx, update.args(id=student.pk, phone="010-9999-9999"))
    assert shown["changes"]["phone"]["from"] == "010-****-5678"  # type: ignore[index]


def test_system_check_reports_bad_retention_and_secret_pii(monkeypatch: pytest.MonkeyPatch) -> None:
    ids = {m.id for m in run_checks()}
    assert not {i for i in ids if str(i).startswith("kit_privacy.")}
    with override_settings(
        SANDCORP_KIT={**settings.SANDCORP_KIT, "PRIVACY": {"ACCESS_LOG_RETENTION": "6m"}}
    ):
        assert "kit_privacy.E001" in {m.id for m in run_checks()}
    monkeypatch.setattr(
        Student, "kit_fields", {"phone": FieldRule(secret=True, pii="phone")}, raising=False
    )
    assert "kit_privacy.E003" in {m.id for m in run_checks()}


def test_purge_job_is_registered_and_runs_per_tenant(tenant: Tenant) -> None:
    job = registered("privacy.access_log.purge")
    assert job is not None and job.scope == "tenant"
    clock = FixedClock(datetime(2026, 3, 10, tzinfo=UTC))
    with use_clock(clock):
        access.record("view")
        clock.advance(400 * 86400)
        assert access.purge_expired() == 1
