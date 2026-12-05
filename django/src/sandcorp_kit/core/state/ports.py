"""상태 백엔드 포트 셋 — `RefreshTokenStore`·`DistributedLock`·`KitCache`.

명세는 spec/modules/core.md 「상태 백엔드」.

- 키트가 프로세스 메모리나 DB 에 두던 상태를 `KIT_STATE_BACKEND`(db·redis·memory) 하나로 고른다.
- 토큰은 원문이 아니라 해시(`token_hash`)로만 오간다 — 어느 백엔드도 원문을 받지 못한다.
- 시각은 부르는 쪽이 `at` 으로 넘긴다(코어 `now()`) — 백엔드가 제 시계를 따로 읽지 않는다. 단
  `KitCache`·`DistributedLock` 의 TTL 은 백엔드 시계(실시간)다.
"""

from __future__ import annotations

import enum
import time
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

# ── 리프레시 토큰 ─────────────────────────────────────────────────────────


class Outcome(enum.Enum):
    OK = "ok"  # 쓸 수 있다(`rotate` 에서는 회전했다)
    REPLAY = "replay"  # 유예 안 같은 클라이언트의 재전송 — 후속 토큰을 그대로 돌려준다
    REUSED = "reused"  # 쓴 토큰의 재사용 — 패밀리를 폐기했다
    INVALID = "invalid"  # 모르는·만료·폐기된 토큰, 다른 클라이언트


@dataclass(frozen=True, slots=True)
class FamilySpec:
    """패밀리를 처음 열 때 정해지는 것. 값은 모두 문자열 id."""

    client_pk: str
    user_pk: str
    tenant_pk: str
    scope: str
    resource: str
    auth_time: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class FamilyInfo:
    id: str
    client_pk: str
    user_pk: str
    tenant_pk: str
    scope: str
    resource: str
    auth_time: int
    revoked: bool
    revoke_reason: str


@dataclass(frozen=True, slots=True)
class Presentation:
    outcome: Outcome
    family: FamilyInfo | None = None  # INVALID 에서는 None 일 수 있다
    # 이 호출이 만든 회전(OK 의 `rotate`)의 표식 — `undo_rotation` 이 내 회전만 되돌린다
    rotation_id: str = ""


class RefreshTokenStore(Protocol):
    """발급·회전·재사용 감지·패밀리 폐기·만료 정리."""

    def start_family(
        self, spec: FamilySpec, *, token_hash: str, expires_at: datetime
    ) -> FamilyInfo:
        """새 패밀리와 그 첫 토큰."""
        ...

    def lookup(self, token_hash: str) -> FamilyInfo | None:
        """부작용 없는 조회(폐기·만료 여부는 보지 않는다) — 회수 엔드포인트용."""
        ...

    def find(
        self,
        token_hash: str,
        *,
        client_pk: str,
        at: datetime,
        replay_hash: str | None = None,
        grace_seconds: int = 0,
    ) -> Presentation:
        """회전하지 않고 상태만 본다. 쓴 토큰이 다시 왔고 유예 재전송이 아니면 패밀리를 폐기하고
        REUSED. `replay_hash` 는 유예 안 재전송이면 이미 있어야 할 후속 토큰의 해시."""
        ...

    def rotate(
        self,
        token_hash: str,
        *,
        client_pk: str,
        at: datetime,
        successor_hash: str,
        successor_expires_at: datetime,
        grace_seconds: int = 0,
    ) -> Presentation:
        """조회·사용 표시·후속 발급을 원자적으로. 같은 토큰으로 동시에 오면 하나만 OK 다.
        `grace_seconds`>0 이면 `successor_hash` 가 곧 유예 재전송의 후속 해시다."""
        ...

    def undo_rotation(self, token_hash: str, *, successor_hash: str, rotation_id: str) -> bool:
        """`rotation_id` 가 가리키는 회전을 되돌린다 — 응답을 못 냈을 때(redis·memory 는 DB 트랜잭션
        밖에서 회전이 바로 반영된다). 옛 토큰을 쓰이지 않은 것으로 되돌리고 못 낸 후속을 지운다.

        그 회전이 아직 그대로이고 아무도 후속을 받아 가지 않았을 때만 한다 — 표식이 다르거나(다른
        요청이 만든 회전), 후속이 이미 쓰였거나, 다른 요청이 유예 재생으로 받아 갔거나, 회전한 적이
        없으면 아무것도 하지 않고 False. 회전이 호출 쪽 DB 트랜잭션 안에서 일어나는 백엔드(db)는
        요청의 롤백이 되돌리므로 항상 False."""
        ...

    def narrow_family(self, family_id: str, scope: str) -> None:
        """패밀리의 스코프를 `scope` 로 바꾼다 — 갱신 때 지금 허용 목록으로 줄인 것을 남긴다. 토큰·
        수명은 그대로이고, 없는 패밀리를 만들지 않는다."""
        ...

    def revoke_family(self, family_id: str, *, reason: str, at: datetime) -> bool:
        """이미 폐기된 패밀리는 그대로 두고 False."""
        ...

    def revoke_matching(
        self,
        *,
        reason: str,
        at: datetime,
        user_pk: str | None = None,
        client_pk: str | None = None,
        tenant_pk: str | None = None,
    ) -> int:
        """조건(주어진 것 모두)에 맞는 살아 있는 패밀리를 폐기한다 → 폐기 수."""
        ...

    def client_pks_with_families(self) -> set[str]:
        """패밀리가 하나라도 있는 클라이언트 id(CIMD 정리에서 쓰는 클라이언트를 지키려고)."""
        ...

    def purge_expired(self, *, at: datetime) -> int:
        """만료된 토큰과 토큰이 없어진 패밀리를 지운다 → 지운 토큰 수. 보관 TTL 로 지우는 백엔드
        (redis)는 0."""
        ...


# ── 잠금 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LockHandle:
    name: str
    token: str  # 소유자 표지 — 같은 이름이라도 이 값이 맞아야 해제된다


class DistributedLock(Protocol):
    """이름 붙은 잠금. 기다리지 않는 시도(`acquire`)와 소유자만 하는 해제(`release`)."""

    def acquire(self, name: str, *, ttl: float) -> LockHandle | None:
        """이미 잡혀 있으면 None. `ttl`(초)이 지나면 저절로 풀린다."""
        ...

    def release(self, handle: LockHandle) -> bool:
        """내 잠금이면 풀고 True. 만료됐거나 이미 풀렸으면 False(남의 잠금은 못 푼다)."""
        ...

    def held(
        self, name: str, *, ttl: float, wait: float = 0.0
    ) -> AbstractContextManager[LockHandle | None]:
        """`wait` 초까지 `acquire` 를 되풀이하고 빠질 때 `release`. 끝내 못 잡으면 None."""
        ...


# ── 휘발 캐시 ─────────────────────────────────────────────────────────────


class KitCache(Protocol):
    """키트의 휘발 상태. 값은 문자열, TTL 은 초(백엔드 실시간)."""

    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str, *, ttl: float) -> None: ...

    def add(self, key: str, value: str, *, ttl: float) -> bool:
        """없을 때만 넣는다(`SET NX`). 넣었으면 True."""
        ...

    def delete(self, key: str) -> None: ...

    def incr(self, key: str, *, ttl: float, by: int = 1) -> int:
        """원자 증가(`by` 만큼, 음수면 되돌림) → 증가한 값. 키가 새로 생길 때만 `ttl` 을 건다(고정
        창
        한도 카운터)."""
        ...

    def incr_within(self, key: str, *, ttl: float, by: int, limit: int) -> int | None:
        """`현재값 + by <= limit` 일 때만 원자 증가 → 증가한 값. 넘으면 아무것도 쓰지 않고(키도
        만들지 않는다) `None`. 키가 새로 생길 때만 `ttl` 을 건다. 한도 판정과 증가가 한 연산이라
        거절 뒤에 보상 감소가 필요 없다(그 사이 키가 사라졌다 다시 생겨도 남의 카운터를 건드리지
        않는다)."""
        ...


def acquire_within(
    lock: DistributedLock, name: str, *, ttl: float, wait: float = 0.0
) -> LockHandle | None:
    """`wait` 초 안에 잡히면 핸들, 아니면 None. 구현마다 `held` 가 이것을 쓴다."""
    deadline = time.monotonic() + wait
    while True:
        handle = lock.acquire(name, ttl=ttl)
        if handle is not None or time.monotonic() >= deadline:
            return handle
        time.sleep(0.01)
