"""보관 기간 파기와 동시 쓰기 — 파기가 사슬 머리를 잡은 사이 붙는 기록이 빠지거나 사슬이 끊기지
않는다. SQLite 는 행 잠금이 없어 건너뛴다(PostgreSQL·MySQL 칸에서 돈다).
"""

import threading
from datetime import UTC, datetime
from io import StringIO
from typing import Any

import pytest
from booking.models import Student
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import override_settings

from sandcorp_kit.audit import chain, retention
from sandcorp_kit.audit.models import AuditChainHead, AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.state_backends import lock_waiters, wait_for

pytestmark = pytest.mark.django_db(transaction=True)

OLD = datetime(2024, 1, 1, tzinfo=UTC)
NOW = datetime(2026, 1, 1, tzinfo=UTC)
WAIT = 8


def test_appending_while_the_purge_holds_the_chain_waits_and_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다")
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    section = {"HASH_CHAIN": True, "RETENTION": "365d"}
    holding = threading.Event()
    waited: list[bool] = []
    errors: list[BaseException] = []
    purged: list[retention.Purged] = []
    real = chain.trim_front

    def trim_then_hold(*args: Any, **kwargs: Any) -> Any:  # Any: trim_front 대역
        result = real(*args, **kwargs)  # 지웠고 아직 커밋 전이다
        holding.set()
        every = 0.15 if connection.vendor == "mysql" else 0.01  # MySQL 은 잠금 현황을 캐시한다
        waited.append(wait_for(lambda: lock_waiters() > 0, timeout=WAIT, every=every))
        return result

    def add(phone: str) -> None:
        with with_tenant(hanbit):
            Student.objects.create(name="가상 학생", phone=phone)

    def in_thread(work: Any, at: datetime) -> threading.Thread:  # Any: 인자 없는 호출
        def run() -> None:
            try:
                with use_clock(FixedClock(at)):
                    work()
            except BaseException as error:
                errors.append(error)
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        return thread

    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUDIT": section}):
        with use_clock(FixedClock(OLD)):
            for n in range(3):
                add(f"010-0000-000{n}")
        with use_clock(FixedClock(NOW)):
            add("010-0000-0007")
        monkeypatch.setattr("sandcorp_kit.audit.retention.trim_front", trim_then_hold)

        purger = in_thread(lambda: purged.append(retention.purge_expired()), NOW)
        assert holding.wait(WAIT)
        appender = in_thread(lambda: add("010-0000-0008"), NOW)
        purger.join(WAIT)
        appender.join(WAIT)

        assert not purger.is_alive() and not appender.is_alive()
        assert errors == []
        assert waited == [True]  # 붙이는 쪽이 정말 파기의 잠금을 기다렸다
        assert purged == [retention.Purged(removed=3)]
        assert list(
            AuditEvent.objects.order_by("chain_seq").values_list("chain_seq", flat=True)
        ) == [
            4,
            5,
        ]
        name = f"change:{hanbit.pk}"
        head = AuditChainHead.objects.get(pk=name)
        assert (head.anchor_seq, head.last_seq) == (3, 5)
        out = StringIO()
        call_command("kit_audit_verify", stdout=out)
        assert out.getvalue() == f"ok {name} 2\n"
