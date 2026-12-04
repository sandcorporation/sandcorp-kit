"""같은 새 서비스 클라이언트의 동시 등록 — 두 연결 이상(PostgreSQL·MySQL). SQLite 는 건너뛴다.

둘이 동시에 같은 `(iss, client_id)` 를 같은 역할로 등록하면 둘 다 성공하고(멱등) 행은 하나씩,
`registered`·`role_assigned` 기록도 하나씩이다. MySQL REPEATABLE READ 에서는 진 쪽의 `get_or_create`
가 `IntegrityError` 를 올리므로 잠그는 읽기로 다시 읽는 길을 지난다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import pytest
from django.db import connection

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import clients
from sandcorp_kit.auth.models import ClientRoleAssignment, FederatedClient
from sandcorp_kit.core import ops
from sandcorp_kit.core.models import Tenant

pytestmark = pytest.mark.django_db(transaction=True)

ISS = "https://idp.academy.test"
CLI = ops.system_principal("cli:test", "cli")
WAIT = 20


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")


def run_together(calls: list[Callable[[], object]]) -> list[object]:
    gate = threading.Barrier(len(calls))
    out: list[object] = [None] * len(calls)

    def runner(index: int, call: Callable[[], object]) -> None:
        try:
            gate.wait(WAIT)
            out[index] = call()
        except Exception as error:  # 결과로 돌려준다
            out[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=runner, args=(i, c)) for i, c in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT)
        assert not thread.is_alive()
    return out


def test_concurrent_registration_of_a_new_client_is_idempotent() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")

    def register() -> clients.ClientInfo:
        return clients.register_client(ISS, "bot", "viewer", tenant=hanbit, principal=CLI)

    results = run_together([register, register, register])
    assert all(isinstance(r, clients.ClientInfo) for r in results), results
    assert FederatedClient.objects.count() == ClientRoleAssignment.objects.count() == 1
    actions = sorted(
        AuditEvent.objects.filter(action__startswith="auth.client.").values_list(
            "action", flat=True
        )
    )
    assert actions == ["auth.client.registered", "auth.client.role_assigned"]
    assert sum(1 for r in results if isinstance(r, clients.ClientInfo) and r.changed) == 1
