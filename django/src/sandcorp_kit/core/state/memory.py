"""memory 백엔드 — 시험과 단일 프로세스용. 같은 계약을 프로세스 잠금(`threading.Lock`)으로 지킨다.

프로세스가 둘 이상이면 상태가 갈라지므로 DEBUG 가 아니거나 다중 프로세스가 감지되면 시작 때
시스템 점검이 거절한다(`core/state/checks.py`). 상태는 객체 안에 있어 프로세스가 끝나면 사라진다.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sandcorp_kit.core import ids
from sandcorp_kit.core.state.ports import (
    FamilyInfo,
    FamilySpec,
    LockHandle,
    Outcome,
    Presentation,
    acquire_within,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


@dataclass(slots=True)
class _Token:
    family_id: str
    expires_at: datetime
    used_at: datetime | None = None
    rotation_id: str = ""  # 이 토큰을 쓴 것으로 표시한 회전의 표식
    shared: bool = False  # 다른 요청이 유예 재생으로 후속을 받아 갔다 — 되돌리지 않는다


class MemoryRefreshTokenStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._families: dict[str, FamilyInfo] = {}
        self._tokens: dict[str, _Token] = {}
        self._serial = 0

    def start_family(
        self, spec: FamilySpec, *, token_hash: str, expires_at: datetime
    ) -> FamilyInfo:
        with self._lock:
            self._serial += 1
            info = FamilyInfo(
                id=str(self._serial),
                client_pk=spec.client_pk,
                user_pk=spec.user_pk,
                tenant_pk=spec.tenant_pk,
                scope=spec.scope,
                resource=spec.resource,
                auth_time=spec.auth_time,
                revoked=False,
                revoke_reason="",
            )
            self._families[info.id] = info
            self._tokens[token_hash] = _Token(info.id, expires_at)
            return info

    def lookup(self, token_hash: str) -> FamilyInfo | None:
        with self._lock:
            token = self._tokens.get(token_hash)
            return None if token is None else self._families.get(token.family_id)

    def find(
        self,
        token_hash: str,
        *,
        client_pk: str,
        at: datetime,
        replay_hash: str | None = None,
        grace_seconds: int = 0,
    ) -> Presentation:
        with self._lock:
            return self._evaluate(token_hash, client_pk, at, replay_hash, grace_seconds)[0]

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
        with self._lock:
            replay_hash = successor_hash if grace_seconds else None
            presentation, token = self._evaluate(
                token_hash, client_pk, at, replay_hash, grace_seconds
            )
            if presentation.outcome is Outcome.OK and token is not None:
                token.used_at = at
                token.rotation_id = ids.token_urlsafe(8)
                token.shared = False
                self._tokens[successor_hash] = _Token(token.family_id, successor_expires_at)
                return replace(presentation, rotation_id=token.rotation_id)
            if presentation.outcome is Outcome.REPLAY and token_hash in self._tokens:
                self._tokens[token_hash].shared = True
            return presentation

    def _evaluate(
        self,
        token_hash: str,
        client_pk: str,
        at: datetime,
        replay_hash: str | None,
        grace_seconds: int,
    ) -> tuple[Presentation, _Token | None]:
        token = self._tokens.get(token_hash)
        family = None if token is None else self._families.get(token.family_id)
        if token is None or family is None or family.revoked:
            return Presentation(Outcome.INVALID), None
        same_client = family.client_pk == client_pk
        if token.used_at is not None:
            if same_client and self._graced_replay(token, at, replay_hash, grace_seconds):
                return Presentation(Outcome.REPLAY, family), None
            revoked = replace(family, revoked=True, revoke_reason="reuse")
            self._families[family.id] = revoked
            return Presentation(Outcome.REUSED, revoked), None
        if not same_client or token.expires_at <= at:
            return Presentation(Outcome.INVALID), None
        return Presentation(Outcome.OK, family), token

    def _graced_replay(
        self, token: _Token, at: datetime, replay_hash: str | None, grace_seconds: int
    ) -> bool:
        if not grace_seconds or replay_hash is None or token.used_at is None:
            return False
        if at - token.used_at > timedelta(seconds=grace_seconds):
            return False
        successor = self._tokens.get(replay_hash)
        return (
            successor is not None
            and successor.family_id == token.family_id
            and successor.used_at is None
            and successor.expires_at > at
        )

    def undo_rotation(self, token_hash: str, *, successor_hash: str, rotation_id: str) -> bool:
        with self._lock:
            token = self._tokens.get(token_hash)
            successor = self._tokens.get(successor_hash)
            if (
                token is None
                or token.used_at is None
                or not rotation_id
                or token.rotation_id != rotation_id
                or token.shared
                or successor is None
                or successor.used_at is not None
                or successor.family_id != token.family_id
            ):
                return False
            token.used_at = None
            token.rotation_id = ""
            del self._tokens[successor_hash]
            return True

    def narrow_family(self, family_id: str, scope: str) -> None:
        with self._lock:
            family = self._families.get(family_id)
            if family is not None:
                self._families[family_id] = replace(family, scope=scope)

    def revoke_family(self, family_id: str, *, reason: str, at: datetime) -> bool:
        with self._lock:
            family = self._families.get(family_id)
            if family is None or family.revoked:
                return False
            self._families[family_id] = replace(family, revoked=True, revoke_reason=reason)
            return True

    def revoke_matching(
        self,
        *,
        reason: str,
        at: datetime,
        user_pk: str | None = None,
        client_pk: str | None = None,
        tenant_pk: str | None = None,
    ) -> int:
        with self._lock:
            count = 0
            for family_id, family in list(self._families.items()):
                if family.revoked:
                    continue
                if user_pk is not None and family.user_pk != user_pk:
                    continue
                if client_pk is not None and family.client_pk != client_pk:
                    continue
                if tenant_pk is not None and family.tenant_pk != tenant_pk:
                    continue
                self._families[family_id] = replace(family, revoked=True, revoke_reason=reason)
                count += 1
            return count

    def client_pks_with_families(self) -> set[str]:
        with self._lock:
            return {family.client_pk for family in self._families.values()}

    def purge_expired(self, *, at: datetime) -> int:
        with self._lock:
            gone = [h for h, token in self._tokens.items() if token.expires_at <= at]
            for token_hash in gone:
                del self._tokens[token_hash]
            alive = {token.family_id for token in self._tokens.values()}
            for family_id in [f for f in self._families if f not in alive]:
                del self._families[family_id]
            return len(gone)


class MemoryLock:
    """프로세스 안의 이름 붙은 잠금. 만료는 단조 시계(`time.monotonic`)로 본다."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._held: dict[str, tuple[str, float]] = {}

    def acquire(self, name: str, *, ttl: float) -> LockHandle | None:
        with self._guard:
            current = self._held.get(name)
            if current is not None and current[1] > time.monotonic():
                return None
            token = ids.token_urlsafe(16)
            self._held[name] = (token, time.monotonic() + ttl)
            return LockHandle(name, token)

    def release(self, handle: LockHandle) -> bool:
        with self._guard:
            current = self._held.get(handle.name)
            if current is None or current[0] != handle.token or current[1] <= time.monotonic():
                return False
            del self._held[handle.name]
            return True

    @contextmanager
    def held(self, name: str, *, ttl: float, wait: float = 0.0) -> Iterator[LockHandle | None]:
        handle = acquire_within(self, name, ttl=ttl, wait=wait)
        try:
            yield handle
        finally:
            if handle is not None:
                self.release(handle)


@dataclass(slots=True)
class _Entry:
    value: str
    deadline: float


class MemoryCache:
    """프로세스 안 휘발 캐시 — TTL 은 단조 시계. db 백엔드의 캐시도 이것이다(새 표 없이)."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._entries: dict[str, _Entry] = {}

    def _live(self, key: str) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is not None and entry.deadline <= time.monotonic():
            del self._entries[key]
            return None
        return entry

    def get(self, key: str) -> str | None:
        with self._guard:
            entry = self._live(key)
            return None if entry is None else entry.value

    def set(self, key: str, value: str, *, ttl: float) -> None:
        with self._guard:
            self._entries[key] = _Entry(value, time.monotonic() + ttl)

    def add(self, key: str, value: str, *, ttl: float) -> bool:
        with self._guard:
            if self._live(key) is not None:
                return False
            self._entries[key] = _Entry(value, time.monotonic() + ttl)
            return True

    def delete(self, key: str) -> None:
        with self._guard:
            self._entries.pop(key, None)

    def incr(self, key: str, *, ttl: float, by: int = 1) -> int:
        with self._guard:
            entry = self._live(key)
            if entry is None:
                self._entries[key] = _Entry(str(by), time.monotonic() + ttl)
                return by
            entry.value = str(int(entry.value) + by)
            return int(entry.value)

    def incr_within(self, key: str, *, ttl: float, by: int, limit: int) -> int | None:
        with self._guard:
            entry = self._live(key)
            current = 0 if entry is None else int(entry.value)
            if current + by > limit:
                return None
            if entry is None:
                self._entries[key] = _Entry(str(by), time.monotonic() + ttl)
                return by
            entry.value = str(current + by)
            return current + by
