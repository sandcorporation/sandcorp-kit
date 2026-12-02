"""`RefreshTokenStore` 계약 — db·memory·redis 가 같은 묶음을 통과한다(#168).

토큰은 해시로만 오간다. 시각은 시험이 정한다(`at`). 동시성은 실제 스레드와 실제 DB·Redis 로 돌고
장벽(`Barrier`)으로 맞춘다 — sleep 이 아니다.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth.models import User

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.state import FamilySpec, Outcome, RefreshTokenStore, make_refresh_store
from tests.oauth import oauth_client
from tests.state_backends import REFRESH_BACKENDS, race, skip_reason

T0 = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
TTL = timedelta(days=30)
GRACE = 30
THREADS = 8  # PG 연결 수(기본 100)를 넘지 않는다.


@dataclass(frozen=True)
class World:
    client: str
    other_client: str
    user: str
    tenant: str


@pytest.fixture(params=REFRESH_BACKENDS)
def backend(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def store(backend: str) -> Iterator[RefreshTokenStore]:
    reason = skip_reason(backend)
    if reason:
        pytest.skip(reason)
    made = make_refresh_store(backend, redis_url=_redis_url())
    yield made
    purge = getattr(made, "flush", None)
    if purge is not None:
        purge()


def _redis_url() -> str:
    import os

    return os.environ.get("KIT_TEST_REDIS_URL", "")


@pytest.fixture
def world() -> World:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    user = User.objects.create(username="owner")
    return World(
        client=str(oauth_client("app-a").pk),
        other_client=str(oauth_client("app-b").pk),
        user=str(user.pk),
        tenant=str(tenant.pk),
    )


def _open(store: RefreshTokenStore, world: World, token: str, *, at: datetime = T0) -> str:
    """패밀리 하나와 첫 토큰 → 패밀리 id."""
    family = store.start_family(
        FamilySpec(
            client_pk=world.client,
            user_pk=world.user,
            tenant_pk=world.tenant,
            scope="booking.read",
            resource="https://api.academy.test/api",
            auth_time=int(at.timestamp()),
            created_at=at,
        ),
        token_hash=token,
        expires_at=at + TTL,
    )
    return family.id


def _rotate(
    store: RefreshTokenStore,
    world: World,
    token: str,
    successor: str,
    *,
    at: datetime = T0,
    grace: int = 0,
    client: str | None = None,
) -> Outcome:
    return store.rotate(
        token,
        client_pk=client or world.client,
        at=at,
        successor_hash=successor,
        successor_expires_at=at + TTL,
        grace_seconds=grace,
    ).outcome


pytestmark = pytest.mark.django_db


# ── 발급·회전·재사용 ──────────────────────────────────────────────────────


def test_start_family_then_find_reports_the_family(store: RefreshTokenStore, world: World) -> None:
    family_id = _open(store, world, "t1")
    found = store.find("t1", client_pk=world.client, at=T0)
    assert found.outcome is Outcome.OK
    assert found.family is not None
    assert (found.family.id, found.family.scope, found.family.user_pk) == (
        family_id,
        "booking.read",
        world.user,
    )
    assert not found.family.revoked
    looked = store.lookup("t1")
    assert looked is not None and looked.id == family_id
    assert store.lookup("nope") is None
    assert store.find("nope", client_pk=world.client, at=T0).outcome is Outcome.INVALID


def test_rotate_marks_used_and_issues_a_working_successor(
    store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    assert _rotate(store, world, "t1", "t2") is Outcome.OK
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.OK
    assert _rotate(store, world, "t2", "t3") is Outcome.OK


def test_reuse_revokes_the_family(store: RefreshTokenStore, world: World) -> None:
    family_id = _open(store, world, "t1")
    _rotate(store, world, "t1", "t2")
    again = store.rotate(
        "t1",
        client_pk=world.client,
        at=T0 + timedelta(seconds=1),
        successor_hash="t3",
        successor_expires_at=T0 + TTL,
    )
    assert again.outcome is Outcome.REUSED
    assert again.family is not None and again.family.id == family_id
    # 폐기된 패밀리: 이긴 쪽이 받은 후속 토큰도 못 쓴다
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.INVALID
    looked = store.lookup("t2")
    assert looked is not None and looked.revoked and looked.revoke_reason == "reuse"


def test_find_of_a_used_token_is_reuse_and_revokes(store: RefreshTokenStore, world: World) -> None:
    _open(store, world, "t1")
    _rotate(store, world, "t1", "t2")
    assert store.find("t1", client_pk=world.client, at=T0).outcome is Outcome.REUSED
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.INVALID


def test_another_clients_refresh_is_denied_and_changes_nothing(
    store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    assert _rotate(store, world, "t1", "t2", client=world.other_client) is Outcome.INVALID
    assert store.find("t1", client_pk=world.other_client, at=T0).outcome is Outcome.INVALID
    # 토큰은 쓰이지 않았다 — 주인은 그대로 회전한다
    assert _rotate(store, world, "t1", "t2") is Outcome.OK


def test_another_client_replaying_a_used_token_is_reuse_even_inside_grace(
    store: RefreshTokenStore, world: World
) -> None:
    """유예 재전송은 그 패밀리의 클라이언트만(0.5.0 계약) — 남이 내면 재사용이라 패밀리를 폐기."""
    _open(store, world, "t1")
    _rotate(store, world, "t1", "t2", grace=GRACE)
    replay = store.rotate(
        "t1",
        client_pk=world.other_client,
        at=T0 + timedelta(seconds=5),
        successor_hash="t2",
        successor_expires_at=T0 + TTL,
        grace_seconds=GRACE,
    )
    assert replay.outcome is Outcome.REUSED
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.INVALID


def test_expired_token_is_rejected(store: RefreshTokenStore, world: World) -> None:
    _open(store, world, "t1")
    inside = T0 + TTL - timedelta(seconds=1)
    assert store.find("t1", client_pk=world.client, at=inside).outcome is Outcome.OK
    over = T0 + TTL
    assert store.find("t1", client_pk=world.client, at=over).outcome is Outcome.INVALID
    assert _rotate(store, world, "t1", "t2", at=over) is Outcome.INVALID


def test_purge_expired_drops_only_the_expired(store: RefreshTokenStore, world: World) -> None:
    _open(store, world, "old", at=T0 - TTL - timedelta(days=1))
    _open(store, world, "fresh")
    store.purge_expired(at=T0)
    assert store.find("old", client_pk=world.client, at=T0).outcome is Outcome.INVALID
    assert store.find("fresh", client_pk=world.client, at=T0).outcome is Outcome.OK


# ── 유예 ──────────────────────────────────────────────────────────────────


def test_grace_replay_gets_the_same_successor_and_no_revocation(
    store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    assert _rotate(store, world, "t1", "t2", grace=GRACE) is Outcome.OK
    at = T0 + timedelta(seconds=GRACE)  # 경계 포함
    assert _rotate(store, world, "t1", "t2", at=at, grace=GRACE) is Outcome.REPLAY
    assert store.find("t2", client_pk=world.client, at=at).outcome is Outcome.OK


def test_replay_after_grace_or_after_the_successor_was_used_is_reuse(
    store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "a1")
    _rotate(store, world, "a1", "a2", grace=GRACE)
    late = T0 + timedelta(seconds=GRACE + 1)
    assert _rotate(store, world, "a1", "a2", at=late, grace=GRACE) is Outcome.REUSED
    assert store.find("a2", client_pk=world.client, at=late).outcome is Outcome.INVALID

    _open(store, world, "b1")
    _rotate(store, world, "b1", "b2", grace=GRACE)
    assert _rotate(store, world, "b2", "b3", grace=GRACE) is Outcome.OK
    inside = T0 + timedelta(seconds=5)
    assert _rotate(store, world, "b1", "b2", at=inside, grace=GRACE) is Outcome.REUSED


# ── 폐기 ──────────────────────────────────────────────────────────────────


def test_revoke_family_is_idempotent_and_blocks_the_tokens(
    store: RefreshTokenStore, world: World
) -> None:
    family_id = _open(store, world, "t1")
    assert store.revoke_family(family_id, reason="revoked", at=T0)
    assert not store.revoke_family(family_id, reason="again", at=T0)
    assert store.find("t1", client_pk=world.client, at=T0).outcome is Outcome.INVALID
    looked = store.lookup("t1")
    assert looked is not None and looked.revoked and looked.revoke_reason == "revoked"


def test_revoke_matching_filters_and_counts(store: RefreshTokenStore, world: World) -> None:
    _open(store, world, "t1")
    mine = User.objects.create(username="other")
    store.start_family(
        FamilySpec(world.other_client, str(mine.pk), world.tenant, "s", "r", 0, T0),
        token_hash="u1",
        expires_at=T0 + TTL,
    )
    assert store.revoke_matching(reason="x", at=T0, user_pk="999999") == 0
    assert store.revoke_matching(reason="x", at=T0, client_pk=world.other_client) == 1
    assert store.find("u1", client_pk=world.other_client, at=T0).outcome is Outcome.INVALID
    assert store.find("t1", client_pk=world.client, at=T0).outcome is Outcome.OK
    assert store.revoke_matching(reason="y", at=T0, user_pk=world.user, tenant_pk=world.tenant) == 1
    assert store.revoke_matching(reason="y", at=T0, user_pk=world.user) == 0  # 이미 폐기됨
    assert store.client_pks_with_families() == {world.client, world.other_client}


# ── 동시성(실제 스레드·장벽) ──────────────────────────────────────────────


@pytest.fixture
def concurrent(backend: str) -> None:
    reason = skip_reason(backend, concurrent=True)
    if reason:
        pytest.skip(reason)


@pytest.mark.django_db(transaction=True)
def test_concurrent_rotation_of_one_token_has_one_winner(
    concurrent: None, store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    outcomes = race(
        THREADS,
        lambda i: _rotate(store, world, "t1", f"succ-{i}"),
    )
    # 하나만 이기고, 진 쪽 중 처음 온 것이 재사용을 보고 패밀리를 폐기한다(뒤는 이미 폐기됨)
    assert [o.value for o in outcomes].count("ok") == 1
    assert {o.value for o in outcomes} <= {"ok", "reused", "invalid"}
    assert "reused" in {o.value for o in outcomes}
    # 이긴 쪽이 받은 후속 토큰도 못 쓴다
    winners = [i for i in range(THREADS) if store.lookup(f"succ-{i}") is not None]
    assert len(winners) == 1
    assert (
        store.find(f"succ-{winners[0]}", client_pk=world.client, at=T0).outcome is Outcome.INVALID
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_grace_replay_returns_the_same_successor(
    concurrent: None, store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    outcomes = race(
        THREADS,
        lambda i: _rotate(store, world, "t1", "t2", at=T0 + timedelta(seconds=1), grace=GRACE),
    )
    assert sorted(o.value for o in outcomes) == ["ok"] + ["replay"] * (THREADS - 1)
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.OK
    looked = store.lookup("t2")
    assert looked is not None and not looked.revoked


@pytest.mark.django_db(transaction=True)
def test_concurrent_reuse_outside_grace_revokes_the_family(
    concurrent: None, store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    _rotate(store, world, "t1", "t2", grace=GRACE)
    late = T0 + timedelta(seconds=GRACE + 5)
    outcomes = race(THREADS, lambda i: _rotate(store, world, "t1", "t2", at=late, grace=GRACE))
    assert "reused" in {o.value for o in outcomes}
    assert {o.value for o in outcomes} <= {"reused", "invalid"}
    looked = store.lookup("t2")
    assert looked is not None and looked.revoked and looked.revoke_reason == "reuse"
