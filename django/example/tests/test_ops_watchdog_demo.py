"""데모 시나리오 — 운영 감시(M14): 워커가 멈추면 운영자에게 메일이 1통 가고 30분 동안 늘지 않는다.

감시는 Outbox 를 거치지 않고(워커가 죽어 있다) 메일 채널로 바로 보낸다. 감시 프로세스가 없어도
`/readyz` 판정은 같다.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.test import Client, override_settings

from sandcorp_kit.core import watchdog
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Outbox
from tests.lean_seed import lean_demo_seed
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

START = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
OPERATOR = "ops@example.com"


def _seed() -> bool:
    """데모 씨앗을 모듈에서 한 번 심는다(`shared_rows.py`)."""
    lean_demo_seed("pw-for-test")
    return True


seeded = shared_fixture(_seed, name="seeded")


@pytest.fixture
def operations(tmp_path: Path, seeded: bool) -> Iterator[FixedClock]:
    kit = {
        **settings.SANDCORP_KIT,
        "WATCHDOG": {
            "EMAIL": [OPERATOR],
            "TENANT": "hanbit",
            "STATE_FILE": str(tmp_path / "watchdog.json"),
            "DISK": {"PATHS": [str(tmp_path)], "MIN_FREE_PERCENT": 0},
        },
    }
    with use_clock(FixedClock(START)) as clock, override_settings(SANDCORP_KIT=kit):
        assert isinstance(clock, FixedClock)
        yield clock


def _readyz() -> tuple[int, dict[str, str]]:
    response = Client().get("/readyz")
    return response.status_code, response.json()["checks"]


def test_worker_stop_mails_the_operator_once_in_thirty_minutes(operations: FixedClock) -> None:
    call_command("kit_worker", "--once")  # 박동 한 번
    call_command("kit_watchdog", "--once")
    assert mail.outbox == []  # 살아 있다
    assert _readyz()[1]["worker"] == "ok"

    operations.advance(10 * 60)  # 워커가 멈춘 채 10분
    call_command("kit_watchdog", "--once")
    assert [m.to for m in mail.outbox] == [[OPERATOR]]
    assert "워커 박동" in mail.outbox[0].body

    for _ in range(6):  # 5분 주기로 30분
        operations.advance(5 * 60)
        call_command("kit_watchdog", "--once")
    assert len(mail.outbox) == 1
    assert Outbox.objects.filter(topic__startswith="watchdog").count() == 0  # Outbox 를 거치지 않음


def test_readyz_is_the_same_with_or_without_the_watchdog(operations: FixedClock) -> None:
    operations.advance(10 * 60)
    before = _readyz()
    call_command("kit_watchdog", "--once")  # 감시가 돌든
    assert _readyz() == before
    watchdog.state_path().unlink()  # 감시 기록이 없든
    assert _readyz() == before
    assert before[0] == 503  # 워커가 멈춰 있는 것은 readyz 가 스스로 안다
