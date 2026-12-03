"""`RefreshTokenStore` 계약 — db·memory·redis 가 같은 묶음을 통과한다(#168).

토큰은 해시로만 오간다. 시각은 시험이 정한다(`at`). 동시성은 실제 스레드와 실제 DB·Redis 로 돌고
장벽(`Barrier`)으로 맞춘다 — sleep 이 아니다.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth.models import User

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.state import (
    FamilySpec,
    Outcome,
    Presentation,
    RefreshTokenStore,
    make_refresh_store,
)
from tests.oauth import oauth_client
from tests.state_backends import REFRESH_BACKENDS, race, redis_url, skip_reason, wait_for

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
    made = make_refresh_store(backend, redis_url=redis_url(), namespace=f"t{uuid.uuid4().hex[:8]}")
    yield made
    purge = getattr(made, "flush", None)
    if purge is not None:
        purge()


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


def _open(
    store: RefreshTokenStore,
    world: World,
    token: str,
    *,
    at: datetime = T0,
    ttl: timedelta = TTL,
) -> str:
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
        expires_at=at + ttl,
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

SHORT = timedelta(milliseconds=200)  # redis 의 키 TTL 은 실시간이라 첫 토큰만 짧게 둔다


def _pass_real_ttl(backend: str, store: RefreshTokenStore) -> None:
    """redis 의 실시간 TTL 이 `SHORT` 를 넘기게 기다린다(db·memory 는 `at` 뿐이라 안 기다린다).
    서버 시계로 `SHORT` 만 사는 키를 두고 그 키가 사라지는 사건을 본다 — 고정 sleep 이 아니다."""
    if backend != "redis":
        return
    client = store._r  # type: ignore[attr-defined]
    sentinel = f"{store._p}sentinel:{uuid.uuid4().hex}"  # type: ignore[attr-defined]
    client.set(sentinel, "1", px=int(SHORT.total_seconds() * 1000))
    assert wait_for(lambda: not client.exists(sentinel), timeout=5.0)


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


def test_narrow_family_changes_only_the_scope_and_never_creates_one(
    store: RefreshTokenStore, world: World
) -> None:
    family_id = _open(store, world, "t1")
    store.narrow_family(family_id, "")
    store.narrow_family("999999", "booking.update")
    assert _rotate(store, world, "t1", "t2") is Outcome.OK
    after = store.find("t2", client_pk=world.client, at=T0).family
    assert after is not None
    assert (after.id, after.scope, after.user_pk) == (family_id, "", world.user)
    assert store.revoke_matching(reason="x", at=T0) == 1  # 없는 패밀리는 생기지 않았다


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


def test_revoke_matching_finds_a_family_rotated_past_its_first_ttl(
    backend: str, store: RefreshTokenStore, world: World
) -> None:
    """회전으로 30일을 넘겨 사는 패밀리는 첫 토큰의 수명이 지난 뒤에도 사용자·클라이언트·테넌트
    조건으로 폐기된다(비밀번호 변경·비활성·grant 회수). 조건마다 다른 패밀리를 쓴다."""
    other_user = str(User.objects.create(username="other").pk)
    other_tenant = str(Tenant.objects.create(slug="second", name="둘째 학원").pk)
    by_user = (world.client, world.user, world.tenant)
    by_client = (world.other_client, other_user, world.tenant)
    by_tenant = (world.client, other_user, other_tenant)
    for index, (client, user, tenant) in enumerate((by_user, by_client, by_tenant)):
        store.start_family(
            FamilySpec(client, user, tenant, "booking.read", "r", 0, T0),
            token_hash=f"a{index}",
            expires_at=T0 + SHORT,
        )
        rotated = store.rotate(
            f"a{index}",
            client_pk=client,
            at=T0 + SHORT / 4,
            successor_hash=f"b{index}",
            successor_expires_at=T0 + TTL,
        )
        assert rotated.outcome is Outcome.OK
    _pass_real_ttl(backend, store)
    later = T0 + timedelta(seconds=1)
    assert store.client_pks_with_families() == {world.client, world.other_client}
    assert store.revoke_matching(reason="x", at=later, user_pk=world.user) == 1
    assert store.revoke_matching(reason="y", at=later, client_pk=world.other_client) == 1
    assert store.revoke_matching(reason="z", at=later, tenant_pk=other_tenant) == 1
    for index, (client, _, _) in enumerate((by_user, by_client, by_tenant)):
        assert store.find(f"b{index}", client_pk=client, at=later).outcome is Outcome.INVALID


def test_reuse_of_a_used_token_after_its_own_expiry_still_revokes_the_family(
    backend: str, store: RefreshTokenStore, world: World
) -> None:
    """쓴 토큰은 그 자신의 만료가 지나도 패밀리가 사는 동안 「쓴 토큰」으로 남는다(재사용 감지)."""
    family_id = _open(store, world, "t1", ttl=SHORT)
    assert _rotate(store, world, "t1", "t2", at=T0 + SHORT / 4) is Outcome.OK
    _pass_real_ttl(backend, store)
    later = T0 + timedelta(seconds=1)
    assert _rotate(store, world, "t1", "x", at=later) is Outcome.REUSED
    looked = store.lookup("t2")
    assert looked is not None and looked.id == family_id
    assert looked.revoked and looked.revoke_reason == "reuse"


# ── 회전 되돌리기(응답을 못 낸 회전) ──────────────────────────────────────

# 회전이 호출 쪽 DB 트랜잭션 안에서 일어나는 db 는 요청 롤백이 되돌리므로 `undo_rotation` 이
# 하지 않는다(False). memory·redis 는 트랜잭션 밖이라 이 요청이 만든 회전을 직접 되돌린다.
UNDOES = {"db": False, "memory": True, "redis": True}


def _rotation(
    store: RefreshTokenStore, world: World, token: str, successor: str, *, grace: int = 0
) -> Presentation:
    return store.rotate(
        token,
        client_pk=world.client,
        at=T0,
        successor_hash=successor,
        successor_expires_at=T0 + TTL,
        grace_seconds=grace,
    )


@pytest.mark.parametrize("grace", [0, GRACE])
def test_undo_rotation_reverts_only_where_the_rotation_is_outside_the_transaction(
    backend: str, store: RefreshTokenStore, world: World, grace: int
) -> None:
    _open(store, world, "t1")
    made = _rotation(store, world, "t1", "t2", grace=grace)
    assert made.outcome is Outcome.OK and made.rotation_id
    assert (
        store.undo_rotation("t1", successor_hash="t2", rotation_id=made.rotation_id)
        is (UNDOES[backend])
    )
    if UNDOES[backend]:
        # 옛 토큰은 쓰이지 않은 것으로 돌아왔고, 못 낸 후속 토큰은 없다
        assert store.lookup("t2") is None
        again = _rotation(store, world, "t1", "t3", grace=grace)
        assert again.outcome is Outcome.OK
        assert store.find("t3", client_pk=world.client, at=T0).outcome is Outcome.OK
        looked = store.lookup("t3")
        assert looked is not None and not looked.revoked
    else:
        assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.OK


def test_undo_rotation_does_nothing_once_the_successor_was_used_or_never_issued(
    store: RefreshTokenStore, world: World
) -> None:
    _open(store, world, "t1")
    assert not store.undo_rotation("t1", successor_hash="t2", rotation_id="x")  # 회전한 적 없다
    made = _rotation(store, world, "t1", "t2")
    assert _rotate(store, world, "t2", "t3") is Outcome.OK  # 후속이 이미 쓰였다
    assert not store.undo_rotation("t1", successor_hash="t2", rotation_id=made.rotation_id)
    assert not store.undo_rotation("nope", successor_hash="t2", rotation_id=made.rotation_id)
    assert store.find("t3", client_pk=world.client, at=T0).outcome is Outcome.OK


def test_undo_rotation_leaves_a_successor_that_a_graced_replay_received(
    store: RefreshTokenStore, world: World
) -> None:
    """다른 요청이 유예 재생으로 그 후속을 받아 갔으면 되돌리지 않는다(받아 간 쪽이 빠지지 않게)."""
    _open(store, world, "t1")
    made = _rotation(store, world, "t1", "t2", grace=GRACE)
    replay = _rotation(store, world, "t1", "t2", grace=GRACE)
    assert replay.outcome is Outcome.REPLAY
    assert not store.undo_rotation("t1", successor_hash="t2", rotation_id=made.rotation_id)
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.OK
    assert _rotate(store, world, "t1", "t2", grace=GRACE) is Outcome.REPLAY  # 옛 토큰은 쓰인 채


def test_undo_rotation_never_reverts_a_rotation_another_request_made(
    store: RefreshTokenStore, world: World
) -> None:
    """같은 유예에서는 옛·후속 해시 쌍이 같다 — 되돌림은 표식(`rotation_id`)이 맞을 때만."""
    _open(store, world, "t1")
    first = _rotation(store, world, "t1", "t2", grace=GRACE)
    store.undo_rotation("t1", successor_hash="t2", rotation_id=first.rotation_id)
    second = _rotation(store, world, "t1", "t2", grace=GRACE)  # 다른 요청의 회전(db 는 재생)
    assert second.outcome in (Outcome.OK, Outcome.REPLAY)
    assert second.rotation_id != first.rotation_id
    assert not store.undo_rotation("t1", successor_hash="t2", rotation_id=first.rotation_id)
    assert store.find("t2", client_pk=world.client, at=T0).outcome is Outcome.OK
    assert _rotate(store, world, "t1", "t2", grace=GRACE) is Outcome.REPLAY


def test_start_family_never_shortens_an_index_ttl(
    backend: str, store: RefreshTokenStore, world: World
) -> None:
    """더 짧은 만료의 새 패밀리가 같은 사용자의 살아 있는 다른 패밀리 색인 TTL 을 줄이지 않는다."""
    _open(store, world, "long1")
    _rotate(store, world, "long1", "long2")
    _open(store, world, "short1", ttl=SHORT)
    _pass_real_ttl(backend, store)
    later = T0 + timedelta(seconds=1)
    assert store.revoke_matching(reason="x", at=later, user_pk=world.user) >= 1
    assert store.find("long2", client_pk=world.client, at=later).outcome is Outcome.INVALID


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
