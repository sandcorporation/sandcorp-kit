"""가벼운 데모 시드 — 직원·수업·예약·상품은 그대로 두고 AI 규칙 실행·요약·사용량만 건너뛴다.

커머스·문의·운영 시나리오는 그 셋을 보지 않는다. 시드 하나가 이것들에 DB 왕복을 수백 번 쓰므로
보지 않는 시험은 건너뛴다(AI·사용량을 보는 시험은 `call_command("demo_seed")` 그대로)."""

from __future__ import annotations

import pytest
from booking import automation
from booking.management.commands import demo_seed
from django.core.management import call_command

from sandcorp_kit.ai import rules
from sandcorp_kit.core.models import Tenant


def _lean(patch: pytest.MonkeyPatch) -> None:
    for name in ("_seed_summary", "_seed_usage"):
        patch.setattr(demo_seed, name, lambda *a, **k: None)
    patch.setattr(automation, "fire_unpaid", lambda *a, **k: None)
    patch.setattr(rules, "process_due", lambda *a, **k: None)


def lean_demo_seed(password: str) -> None:
    with pytest.MonkeyPatch.context() as patch:
        _lean(patch)
        call_command("demo_seed", password=password)


def lean_seed(slug: str, name: str, password: str) -> Tenant:
    with pytest.MonkeyPatch.context() as patch:
        _lean(patch)
        return demo_seed.seed(slug, name, password)
