"""`federated_user()` 첫 연결 경합(#125) — 같은 `(iss, sub)` 의 첫 요청 둘이 동시에 온다.

두 요청이 훅 안 장벽(`threading.Barrier`)에서 만난 뒤 둘 다 행 만들기로 간다 — 하나가 이기고
진 쪽은 유일 제약 위반 대신 `(iss, sub)` 를 다시 읽는다. 이긴 행의 사용자가 이 요청의 훅 사용자와
같으면 둘 다 성공하고 `FederatedSubject` 는 1행, 다르면 진 쪽이 401 `unmapped_subject`(500 아님).
들어가는 길마다: `BearerMiddleware`(API·MCP)와 `authenticate` 직접 호출. 경합 시험은
PostgreSQL·MySQL 에서만 돈다(SQLite 메모리는 연결이 하나) — 결정적인 시험은 어디서나 돈다.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection, connections, transaction
from django.test import Client, RequestFactory, override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.resource import authenticate, federated_user
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import validate_access_token
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.models import Tenant
from tests.federated_hook import WAIT, hook
from tests.mcp import post, rpc
from tests.people import member

ISS = "https://idp.academy.test"
JWKS = "https://idp.academy.test/.well-known/jwks.json"
AUD = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"
HOOK = "tests.federated_hook.first_federated"


@pytest.fixture(autouse=True)
def _reset_hook() -> Iterator[None]:
    hook.users, hook.barrier, hook.before_return, hook.calls = [], None, None, 0
    yield


@pytest.fixture
def idp() -> Iterator[FakeIssuer]:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"])["ON_FIRST_FEDERATED_LOGIN"] = HOOK
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        issuer = FakeIssuer(ISS, JWKS, audience=AUD, tenant_claim="academy")
        clear_jwks_caches()
        with use_network(issuer.network), override_settings(SANDCORP_KIT=kit):
            validate_access_token(issuer.token("warmup"))  # JWKS 를 미리 받는다
            yield issuer
        clear_jwks_caches()


def _staff(tenant: Tenant, name: str) -> User:
    return member(tenant, name, "staff").user


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Tenant": "hanbit"}


# ── 결정적: 진 쪽을 훅 안에서 흉내 낸다(어느 DB 에서나) ──────────────────────────


def _lose_to(winner: User) -> Callable[[User | None], None]:
    """훅이 도는 사이 다른 요청이 먼저 행을 만들어 둔 것처럼."""

    def make(user: User | None) -> None:
        FederatedSubject.objects.create(
            iss=ISS, sub="newcomer", user=winner, created_at=datetime.now(UTC)
        )

    return make


@pytest.mark.django_db
def test_lost_race_with_same_user_still_succeeds(idp: FakeIssuer) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher = _staff(hanbit, "teacher")
    hook.users, hook.before_return = [teacher], _lose_to(teacher)
    token = idp.token("newcomer", scope="booking.read", tenant="hanbit")
    response = Client().get("/api/bookings", headers=_bearer(token))
    assert response.status_code == 200
    assert FederatedSubject.objects.get(iss=ISS, sub="newcomer").user == teacher


@pytest.mark.django_db
def test_lost_race_with_other_user_is_unmapped_not_a_leak(idp: FakeIssuer) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    winner, loser = _staff(hanbit, "winner"), _staff(hanbit, "loser")
    hook.users, hook.before_return = [loser], _lose_to(winner)
    token = idp.token("newcomer", scope="booking.read", tenant="hanbit")
    response = Client().get("/api/bookings", headers=_bearer(token))
    assert (response.status_code, response.json()["error"]) == (401, "invalid_token")
    assert AuditEvent.objects.filter(
        action="auth.token.rejected", meta__reason="unmapped_subject"
    ).exists()
    # 진 쪽 요청은 이긴 행의 사용자로 처리되지 않았고 행은 그대로 이긴 쪽의 것이다.
    assert FederatedSubject.objects.get(iss=ISS, sub="newcomer").user == winner
    assert "winner" not in response.content.decode()


@pytest.mark.django_db
def test_lost_race_to_an_inactive_user_is_refused(idp: FakeIssuer) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher = _staff(hanbit, "teacher")
    teacher.is_active = False
    teacher.save()
    hook.users, hook.before_return = [teacher], _lose_to(teacher)
    token = idp.token("newcomer", scope="booking.read", tenant="hanbit")
    response = Client().get("/api/bookings", headers=_bearer(token))
    assert response.status_code == 401
    assert AuditEvent.objects.filter(
        action="auth.token.rejected", meta__reason="inactive_user"
    ).exists()


@pytest.mark.django_db
def test_hook_none_and_known_subject_are_unchanged(idp: FakeIssuer) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    hook.users = [None]
    token = idp.token("newcomer", scope="booking.read", tenant="hanbit")
    assert Client().get("/api/bookings", headers=_bearer(token)).status_code == 401
    assert not FederatedSubject.objects.exists()
    assert AuditEvent.objects.filter(
        action="auth.token.rejected", meta__reason="unmapped_subject"
    ).exists()
    teacher = _staff(hanbit, "teacher")
    FederatedSubject.objects.create(
        iss=ISS, sub="known", user=teacher, created_at=datetime.now(UTC)
    )
    known = idp.token("known", scope="booking.read", tenant="hanbit")
    assert Client().get("/api/bookings", headers=_bearer(known)).status_code == 200
    assert hook.calls == 1  # 아는 주체는 훅을 부르지 않는다


# ── 경합: 두 요청이 훅 안 장벽에서 만난다(PostgreSQL·MySQL) ─────────────────────


def _api(idp: FakeIssuer) -> Callable[[], int]:
    token = idp.token("newcomer", scope="booking.read", tenant="hanbit")
    return lambda: Client().get("/api/bookings", headers=_bearer(token)).status_code


def _mcp(idp: FakeIssuer) -> Callable[[], int]:
    token = idp.token("newcomer", scope="booking.read", aud=MCP)
    return lambda: post(Client(), rpc("ping"), token=token, **{"X-Tenant": "hanbit"}).status_code


def _direct(idp: FakeIssuer) -> Callable[[], int]:
    access = validate_access_token(idp.token("newcomer", scope="booking.read", tenant="hanbit"))

    def call() -> int:
        try:
            authenticate(RequestFactory().get("/api/bookings"), access)
        except KitError as failure:
            return failure.status
        return 200

    return call


ENTRIES = {"api": _api, "mcp": _mcp, "authenticate": _direct}


def _race(call: Callable[[], int]) -> list[int]:
    hook.barrier = threading.Barrier(2)
    results: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def run() -> None:
        try:
            status = call()  # 잠금 밖 — 두 요청이 정말 동시에 돈다
            with lock:
                results.append(status)
        except BaseException as failure:
            with lock:
                errors.append(failure)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT * 2)
    assert not errors, errors  # 500(처리 안 된 예외)이 없다
    assert hook.barrier.n_waiting == 0 and not any(t.is_alive() for t in threads)
    return sorted(results)


@pytest.fixture
def server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("경합은 PostgreSQL·MySQL 칸에서 돈다(SQLite 메모리는 연결이 하나)")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("entry", sorted(ENTRIES))
def test_same_user_race_both_succeed_with_one_row(
    entry: str, idp: FakeIssuer, server_db: None
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher = _staff(hanbit, "teacher")
    hook.users = [teacher]
    assert _race(ENTRIES[entry](idp)) == [200, 200]
    assert hook.calls == 2  # 둘 다 훅을 거쳤다
    assert FederatedSubject.objects.filter(iss=ISS, sub="newcomer").count() == 1
    assert FederatedSubject.objects.get(iss=ISS, sub="newcomer").user == teacher


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("entry", sorted(ENTRIES))
def test_other_user_race_loser_is_unmapped_never_the_winner(
    entry: str, idp: FakeIssuer, server_db: None
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    first, second = _staff(hanbit, "first"), _staff(hanbit, "second")
    hook.users = [first, second]  # 요청마다 다른 사용자를 내는 훅(멱등이 아니다 — 시험용)
    assert _race(ENTRIES[entry](idp)) == [200, 401]
    rows = FederatedSubject.objects.filter(iss=ISS, sub="newcomer")
    assert rows.count() == 1
    assert rows.get().user in (first, second)
    assert AuditEvent.objects.filter(
        action="auth.token.rejected", meta__reason="unmapped_subject"
    ).exists()


def _isolation(level: str) -> None:
    if connection.vendor == "mysql":
        with connection.cursor() as cursor:
            cursor.execute(f"SET SESSION TRANSACTION ISOLATION LEVEL {level}")


@pytest.mark.django_db(transaction=True)
def test_loser_in_an_outer_transaction_still_sees_the_winner(
    idp: FakeIssuer, server_db: None
) -> None:
    """요청 전체를 트랜잭션으로 감싼 앱(`ATOMIC_REQUESTS`) — MySQL REPEATABLE READ 는 첫 읽기의
    스냅숏이 이긴 쪽의 커밋을 가린다. 다시 읽기가 잠금 읽기라서 그래도 이긴 행을 본다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    teacher = _staff(hanbit, "teacher")
    hook.users = [teacher]

    def commit_in_other_connection(_: User | None) -> None:
        def win() -> None:
            FederatedSubject.objects.create(
                iss=ISS, sub="newcomer", user=teacher, created_at=datetime.now(UTC)
            )
            connections.close_all()

        other = threading.Thread(target=win)
        other.start()
        other.join(WAIT)

    hook.before_return = commit_in_other_connection
    access = validate_access_token(idp.token("newcomer", scope="booking.read", tenant="hanbit"))
    try:
        _isolation("REPEATABLE READ")  # Django 의 MySQL 기본은 READ COMMITTED — 앱이 바꾼 경우
        with transaction.atomic():
            assert federated_user(access) == teacher
    finally:
        _isolation("READ COMMITTED")
    assert FederatedSubject.objects.filter(iss=ISS, sub="newcomer").count() == 1
