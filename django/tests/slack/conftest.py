"""Slack 시험 픽스처 — 테넌트 둘, 기록하는 카드 종류, 깨끗한 fake 작업 공간."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.slack import fake
from sandcorp_kit.slack.cards import CARD_KINDS
from tests.slack_helpers import NOW, Recorder, Workspace, connect, teacher


@pytest.fixture(autouse=True)
def _clean_slack() -> Iterator[None]:
    fake.reset()
    with use_clock(FixedClock(NOW)):
        yield
    fake.reset()


@pytest.fixture
def recorder() -> Iterator[Recorder]:
    found = Recorder()
    with CARD_KINDS.override({"demo": found.kind()}):
        yield found


@pytest.fixture
def hanbit(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def dasom(db: None) -> Tenant:
    return Tenant.objects.create(slug="dasom", name="다솜")


@pytest.fixture
def space(hanbit: Tenant, recorder: Recorder) -> Workspace:
    """한빛이 team T0001 을 연결했고 교사 한 명(메일이 Slack 사용자 U0001 과 같다)이 있다."""
    teacher(hanbit)
    return connect(hanbit)
