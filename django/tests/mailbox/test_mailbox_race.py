"""접근 토큰 갱신 동시성 — 두 연결(PostgreSQL·MySQL). SQLite 는 행 잠금이 없어 건너뛴다.

줄을 `select_for_update` 로 잠그고 다시 읽으므로, 같은 줄을 두 곳이 동시에 갱신하려 해도 공급자
호출은 한 번이다. 잠금을 쥔 쪽의 갱신 요청이 공급자에 닿은 순간(`on_refresh`)에 둘째가 정말
행 잠금에서 기다리는 것을 서버에서 확인한 뒤 풀어 준다 — 고정 대기 없이 사건으로 맞춘다.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from django.db import connection

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.service import ensure_access
from sandcorp_kit.mailbox.signals import connection_invalidated
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import connect
from tests.state_backends import lock_waiters, wait_for

pytestmark = pytest.mark.django_db(transaction=True)

WAIT = 15


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


def hold_until_second_waits(fakes: FakeProviders) -> list[bool]:
    """갱신 요청이 공급자에 닿으면 다른 세션이 행 잠금에서 기다릴 때까지 잡아 둔다."""
    seen: list[bool] = []

    def hook() -> None:
        # MySQL 은 시스템 뷰가 0.15초 뒤에 새로 고쳐진다
        every = 0.15 if connection.vendor == "mysql" else 0.01
        seen.append(wait_for(lambda: lock_waiters() > 0, timeout=WAIT, every=every))

    fakes.on_refresh = hook
    return seen


def run_together(sites: Sites, line: MailConnection, count: int = 2) -> list[Any]:
    """줄의 낡은 사본을 하나씩 든 스레드 `count` 개가 한꺼번에 `ensure_access` 를 부른다."""
    gate = threading.Barrier(count)
    out: list[Any] = [None] * count

    def runner(index: int) -> None:
        copy = MailConnection._base_manager.get(pk=line.pk)
        try:
            gate.wait(WAIT)
            with with_tenant(sites.hanbit):
                out[index] = ensure_access(copy)
        except Exception as error:  # 결과로 돌려준다
            out[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=runner, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT * 2)
        assert not thread.is_alive()
    return out


def open_expired_line(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, provider: str, account: str
) -> MailConnection:
    connect(sites.staff("mailbox.manage"), fakes, account, provider=provider)
    clock.advance(3600)  # 접근 토큰 만료
    return MailConnection._base_manager.get()


@pytest.mark.parametrize(("provider", "account"), [("microsoft", "adele"), ("google", "gina")])
def test_two_concurrent_refreshes_call_the_provider_once(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, provider: str, account: str
) -> None:
    line = open_expired_line(sites, fakes, clock, provider, account)
    old = line.access_token
    held = hold_until_second_waits(fakes)
    before = fakes.token_calls
    results = run_together(sites, line)
    assert held == [True]  # 둘째는 정말 행 잠금에서 기다렸다
    assert fakes.token_calls - before == 1
    assert all(isinstance(r, str) for r in results), results
    assert results[0] == results[1] != old  # 둘 다 첫째가 받은 새 토큰
    assert MailConnection._base_manager.get().access_token == results[0]


def test_two_concurrent_invalid_grants_mark_once_and_signal_once(
    sites: Sites, fakes: FakeProviders, clock: FixedClock
) -> None:
    line = open_expired_line(sites, fakes, clock, "microsoft", "adele")
    fakes.revoke("adele")  # 다음 갱신은 invalid_grant
    held = hold_until_second_waits(fakes)
    signals: list[str] = []

    def receive(sender: object, **kwargs: Any) -> None:
        signals.append(kwargs["reason"])

    connection_invalidated.connect(receive, weak=False)
    try:
        before = fakes.token_calls
        results = run_together(sites, line)
    finally:
        connection_invalidated.disconnect(receive)
    assert held == [True]
    assert fakes.token_calls - before == 1  # 둘째는 잠금 뒤 이미 무효인 줄을 보고 멈춘다
    assert all(isinstance(r, NotPermitted) for r in results), results
    assert {r.code for r in results} == {"mailbox_reconnect_needed"}
    assert signals == ["invalid_grant"]
    row = MailConnection._base_manager.get()
    assert (row.status, row.reason) == ("needs_reconnect", "invalid_grant")
    assert AuditEvent.objects.filter(action="mailbox.invalidated").count() == 1
