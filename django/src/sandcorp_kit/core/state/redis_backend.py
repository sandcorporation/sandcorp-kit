"""redis 백엔드 — 여러 프로세스·서버가 상태를 나눈다(`pip install 'sandcorp-kit[redis]'`).

- 회전은 Lua 스크립트 하나다: 조회·사용 표시·후속 토큰 발급이 원자적이다(`_ROTATE`).
- 토큰·패밀리는 HASH 키로 둔다. 키 TTL 이 보관 기한이라 `purge_expired` 는 할 일이 없다. 회전은
  쓴 토큰·패밀리·색인 집합(사용자·클라이언트·테넌트)의 TTL 을 후속 토큰 수명까지 늘린다.
- 시각은 부르는 쪽이 넘긴 `at`(코어 `now()`, 밀리초)을 Lua 인자로 쓴다 — 서버 시계는 안 읽는다.
- Redis Cluster·Sentinel 전용 처리는 하지 않는다(스크립트가 키를 안에서 만들어 서버 하나를 가정).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING, cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.state.ports import (
    FamilyInfo,
    FamilySpec,
    LockHandle,
    Outcome,
    Presentation,
    acquire_within,
)

if TYPE_CHECKING:
    import redis


class StateBackendUnavailable(KitConfigError):
    """redis 백엔드를 고르고도 쓸 수 없다 — 패키지가 없거나 주소가 없다."""


MISSING_PACKAGE = (
    "KIT_STATE_BACKEND 에 redis 를 골랐지만 redis 패키지가 없다 — pip install 'sandcorp-kit[redis]'"
)
MISSING_URL = "KIT_STATE_BACKEND 에 redis 를 골랐지만 KIT_STATE_REDIS_URL 이 없다"


def connect(url: str) -> redis.Redis:
    """문자열 응답(`decode_responses`)의 클라이언트. 패키지·주소가 없으면 분명한 오류."""
    try:
        import redis as redis_package
    except ImportError as error:
        raise StateBackendUnavailable(MISSING_PACKAGE) from error
    if not url:
        raise StateBackendUnavailable(MISSING_URL)
    return redis_package.Redis.from_url(url, decode_responses=True)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


# 조회·사용 표시·후속 발급을 한 번에. mode 가 find 면 읽기만(재사용이면 폐기는 한다).
# ARGV: 1 mode, 2 client, 3 now_ms, 4 grace_ms, 5 replay_hash('' 없음), 6 prefix,
#       7 successor_hash, 8 successor_exp_ms, 9 successor_ttl_ms, 10 rotation_id
# 반환: {outcome, family_id}. Lua 에서 없는 필드는 false 로 온다.
_ROTATE = """
local tok = redis.call('HMGET', KEYS[1], 'fam', 'exp', 'used')
local fam = tok[1]
if not fam then return {'invalid', ''} end
local fkey = ARGV[6] .. 'f:' .. fam
local f = redis.call('HMGET', fkey, 'client', 'revoked', 'user', 'tenant')
if not f[1] or f[2] then return {'invalid', ''} end
local now = tonumber(ARGV[3])
local same = (f[1] == ARGV[2])
if tok[3] then
  local grace = tonumber(ARGV[4])
  if same and ARGV[5] ~= '' and grace > 0 and now - tonumber(tok[3]) <= grace then
    local s = redis.call('HMGET', ARGV[6] .. 't:' .. ARGV[5], 'fam', 'exp', 'used')
    if s[1] == fam and not s[3] and tonumber(s[2]) > now then
      -- 다른 요청이 이 후속을 받아 간다 — 회전한 쪽이 실패해도 되돌리지 않는다.
      if ARGV[1] == 'rotate' then redis.call('HSET', KEYS[1], 'shared', '1') end
      return {'replay', fam}
    end
  end
  redis.call('HSET', fkey, 'revoked', ARGV[3], 'reason', 'reuse')
  return {'reused', fam}
end
if (not same) or tonumber(tok[2]) <= now then return {'invalid', ''} end
if ARGV[1] == 'rotate' then
  redis.call('HSET', KEYS[1], 'used', ARGV[3], 'rot', ARGV[10])
  redis.call('HDEL', KEYS[1], 'shared')
  local skey = ARGV[6] .. 't:' .. ARGV[7]
  redis.call('HSET', skey, 'fam', fam, 'exp', ARGV[8])
  redis.call('PEXPIRE', skey, ARGV[9])
  redis.call('PEXPIRE', fkey, ARGV[9])
  -- 쓴 토큰은 패밀리가 사는 동안 남는다 — 자기 만료 뒤의 재사용도 재사용이다(db 의 used_at).
  redis.call('PEXPIRE', KEYS[1], ARGV[9])
  -- 패밀리가 후속 토큰 수명만큼 더 살므로 색인 집합도 그만큼 산다(revoke_matching 이 찾는다).
  -- 첫 토큰 TTL 에 걸려 이미 사라진 색인에도 이 패밀리를 다시 넣는다.
  local ttl = tonumber(ARGV[9])
  local indexes = {
    ARGV[6] .. 'i:u:' .. f[3],
    ARGV[6] .. 'i:c:' .. f[1],
    ARGV[6] .. 'i:t:' .. f[4],
  }
  for _, ikey in ipairs(indexes) do
    redis.call('SADD', ikey, fam)
    if redis.call('PTTL', ikey) < ttl then redis.call('PEXPIRE', ikey, ttl) end
  end
end
return {'ok', fam}
"""

# 있는 패밀리의 스코프만 바꾼다 — 없는 키를 만들면 TTL 없는 반쪽 패밀리가 남는다. HSET 은 TTL 을
# 그대로 둔다. KEYS[1]=패밀리 키, ARGV: scope
_NARROW = """
if redis.call('EXISTS', KEYS[1]) == 1 then redis.call('HSET', KEYS[1], 'scope', ARGV[1]) end
return 1
"""

# 살아 있는 패밀리만 폐기한다. KEYS[1]=패밀리 키, ARGV: now_ms, reason → 폐기했으면 1.
_REVOKE = """
if redis.call('EXISTS', KEYS[1]) == 0 then return 0 end
if redis.call('HEXISTS', KEYS[1], 'revoked') == 1 then return 0 end
redis.call('HSET', KEYS[1], 'revoked', ARGV[1], 'reason', ARGV[2])
return 1
"""

# 회전을 되돌린다. KEYS[1]=옛 토큰 키, ARGV: prefix, successor_hash, rotation_id → 되돌렸으면 1.
# 표식이 같은(내가 만든) 회전만, 그리고 후속이 쓰이지도 재생으로 넘어가지도 않았을 때만.
_UNDO = """
local tok = redis.call('HMGET', KEYS[1], 'fam', 'used', 'rot', 'shared')
local skey = ARGV[1] .. 't:' .. ARGV[2]
local s = redis.call('HMGET', skey, 'fam', 'used')
if not tok[1] or not tok[2] or ARGV[3] == '' or tok[3] ~= ARGV[3] or tok[4] then return 0 end
if s[1] ~= tok[1] or s[2] then return 0 end
redis.call('HDEL', KEYS[1], 'used', 'rot', 'shared')
redis.call('DEL', skey)
return 1
"""

# 색인 집합에 패밀리를 넣고 TTL 은 늘리기만 한다(더 짧은 패밀리가 줄이지 못하게).
# KEYS[1]=색인 키, ARGV: family_id, ttl_ms
_TOUCH_INDEX = """
redis.call('SADD', KEYS[1], ARGV[1])
if redis.call('PTTL', KEYS[1]) < tonumber(ARGV[2]) then redis.call('PEXPIRE', KEYS[1], ARGV[2]) end
return 1
"""


class RedisRefreshTokenStore:
    def __init__(self, client: redis.Redis, namespace: str = "kit") -> None:
        self._r = client
        self._p = f"{namespace}:rt:"
        self._rotate = client.register_script(_ROTATE)
        self._revoke = client.register_script(_REVOKE)
        self._narrow = client.register_script(_NARROW)
        self._undo = client.register_script(_UNDO)
        self._touch_index = client.register_script(_TOUCH_INDEX)

    # 키 이름
    def _f(self, family_id: str) -> str:
        return f"{self._p}f:{family_id}"

    def _t(self, token_hash: str) -> str:
        return f"{self._p}t:{token_hash}"

    def _index(self, kind: str, pk: str) -> str:
        return f"{self._p}i:{kind}:{pk}"

    def start_family(
        self, spec: FamilySpec, *, token_hash: str, expires_at: datetime
    ) -> FamilyInfo:
        family_id = ids.token_urlsafe(12)
        ttl = max(_ms(expires_at) - _ms(spec.created_at), 1)
        pipe = self._r.pipeline(transaction=True)
        fkey = self._f(family_id)
        pipe.hset(
            fkey,
            mapping={
                "client": spec.client_pk,
                "user": spec.user_pk,
                "tenant": spec.tenant_pk,
                "scope": spec.scope,
                "resource": spec.resource,
                "auth_time": str(spec.auth_time),
            },
        )
        pipe.pexpire(fkey, ttl)
        tkey = self._t(token_hash)
        pipe.hset(tkey, mapping={"fam": family_id, "exp": str(_ms(expires_at))})
        pipe.pexpire(tkey, ttl)
        for kind, pk in (("u", spec.user_pk), ("c", spec.client_pk), ("t", spec.tenant_pk)):
            self._touch_index(keys=[self._index(kind, pk)], args=[family_id, ttl], client=pipe)
        pipe.sadd(f"{self._p}clients", spec.client_pk)
        pipe.execute()
        return self._info(family_id) or FamilyInfo(
            family_id,
            spec.client_pk,
            spec.user_pk,
            spec.tenant_pk,
            spec.scope,
            spec.resource,
            spec.auth_time,
            False,
            "",
        )

    def _info(self, family_id: str) -> FamilyInfo | None:
        fields = cast("dict[str, str]", self._r.hgetall(self._f(family_id)))
        if not fields:
            return None
        return FamilyInfo(
            id=family_id,
            client_pk=fields["client"],
            user_pk=fields["user"],
            tenant_pk=fields["tenant"],
            scope=fields["scope"],
            resource=fields["resource"],
            auth_time=int(fields["auth_time"]),
            revoked="revoked" in fields,
            revoke_reason=fields.get("reason", ""),
        )

    def lookup(self, token_hash: str) -> FamilyInfo | None:
        family_id = cast("str | None", self._r.hget(self._t(token_hash), "fam"))
        return None if family_id is None else self._info(family_id)

    def find(
        self,
        token_hash: str,
        *,
        client_pk: str,
        at: datetime,
        replay_hash: str | None = None,
        grace_seconds: int = 0,
    ) -> Presentation:
        return self._run("find", token_hash, client_pk, at, replay_hash, grace_seconds, "", 0, 1)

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
        replay_hash = successor_hash if grace_seconds else None
        return self._run(
            "rotate",
            token_hash,
            client_pk,
            at,
            replay_hash,
            grace_seconds,
            successor_hash,
            _ms(successor_expires_at),
            max(_ms(successor_expires_at) - _ms(at), 1),
        )

    def _run(
        self,
        mode: str,
        token_hash: str,
        client_pk: str,
        at: datetime,
        replay_hash: str | None,
        grace_seconds: int,
        successor_hash: str,
        successor_exp_ms: int,
        successor_ttl_ms: int,
    ) -> Presentation:
        rotation_id = ids.token_urlsafe(8) if mode == "rotate" else ""
        raw = self._rotate(
            keys=[self._t(token_hash)],
            args=[
                mode,
                client_pk,
                _ms(at),
                grace_seconds * 1000,
                replay_hash or "",
                self._p,
                successor_hash,
                successor_exp_ms,
                successor_ttl_ms,
                rotation_id,
            ],
        )
        outcome, family_id = cast("list[str]", raw)
        if outcome == "invalid":
            return Presentation(Outcome.INVALID)
        return Presentation(
            Outcome(outcome),
            self._info(family_id),
            rotation_id=rotation_id if outcome == "ok" else "",
        )

    def undo_rotation(self, token_hash: str, *, successor_hash: str, rotation_id: str) -> bool:
        return bool(
            self._undo(keys=[self._t(token_hash)], args=[self._p, successor_hash, rotation_id])
        )

    def narrow_family(self, family_id: str, scope: str) -> None:
        self._narrow(keys=[self._f(family_id)], args=[scope])

    def revoke_family(self, family_id: str, *, reason: str, at: datetime) -> bool:
        return bool(self._revoke(keys=[self._f(family_id)], args=[_ms(at), reason]))

    def revoke_matching(
        self,
        *,
        reason: str,
        at: datetime,
        user_pk: str | None = None,
        client_pk: str | None = None,
        tenant_pk: str | None = None,
    ) -> int:
        wanted = [
            self._index(kind, pk)
            for kind, pk in (("u", user_pk), ("c", client_pk), ("t", tenant_pk))
            if pk is not None
        ]
        if wanted:
            members = cast("set[str]", self._r.sinter(wanted))
        else:
            prefix = f"{self._p}f:"
            members = {key.removeprefix(prefix) for key in self._r.scan_iter(f"{prefix}*")}
        return sum(1 for fid in members if self.revoke_family(fid, reason=reason, at=at))

    def client_pks_with_families(self) -> set[str]:
        found: set[str] = set()
        clients_key = f"{self._p}clients"
        for client_pk in cast("set[str]", self._r.smembers(clients_key)):
            index = self._index("c", client_pk)
            members = cast("set[str]", self._r.smembers(index))
            alive = {fid for fid in members if self._r.exists(self._f(fid))}
            if members - alive:
                self._r.srem(index, *(members - alive))
            if alive:
                found.add(client_pk)
            else:
                self._r.srem(clients_key, client_pk)
        return found

    def purge_expired(self, *, at: datetime) -> int:
        return 0  # 키 TTL 이 지운다

    def flush(self) -> None:
        """이 이름공간의 키를 모두 지운다(시험 정리용)."""
        for key in self._r.scan_iter(f"{self._p}*"):
            self._r.delete(key)


_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


class RedisLock:
    """`SET NX PX` 로 잡고 소유자 토큰을 대조하는 Lua 로 푼다. Redlock 이 아니다."""

    def __init__(self, client: redis.Redis, namespace: str = "kit") -> None:
        self._r = client
        self._p = f"{namespace}:lock:"
        self._release = client.register_script(_RELEASE)

    def acquire(self, name: str, *, ttl: float) -> LockHandle | None:
        token = ids.token_urlsafe(16)
        if self._r.set(self._p + name, token, nx=True, px=max(int(ttl * 1000), 1)):
            return LockHandle(name, token)
        return None

    def release(self, handle: LockHandle) -> bool:
        return bool(self._release(keys=[self._p + handle.name], args=[handle.token]))

    @contextmanager
    def held(self, name: str, *, ttl: float, wait: float = 0.0) -> Iterator[LockHandle | None]:
        handle = acquire_within(self, name, ttl=ttl, wait=wait)
        try:
            yield handle
        finally:
            if handle is not None:
                self.release(handle)

    def flush(self) -> None:
        """이 이름공간의 잠금 키를 모두 지운다(시험 정리용)."""
        for key in self._r.scan_iter(f"{self._p}*"):
            self._r.delete(key)


_INCR = """
local value = redis.call('INCRBY', KEYS[1], ARGV[2])
if redis.call('PTTL', KEYS[1]) == -1 then redis.call('PEXPIRE', KEYS[1], ARGV[1]) end
return value
"""


_INCR_WITHIN = """
local raw = redis.call('GET', KEYS[1])
local current = 0
if raw then current = tonumber(raw) end
if current + tonumber(ARGV[2]) > tonumber(ARGV[3]) then return false end
local value = redis.call('INCRBY', KEYS[1], ARGV[2])
if redis.call('PTTL', KEYS[1]) == -1 then redis.call('PEXPIRE', KEYS[1], ARGV[1]) end
return value
"""


class RedisCache:
    """키트의 휘발 상태. TTL 은 Redis 가 센다(실시간). 한도 카운터는 Lua 한 번으로 원자적이다."""

    def __init__(self, client: redis.Redis, namespace: str = "kit") -> None:
        self._r = client
        self._p = f"{namespace}:cache:"
        self._incr = client.register_script(_INCR)
        self._incr_within = client.register_script(_INCR_WITHIN)

    @staticmethod
    def _px(ttl: float) -> int:
        return max(int(ttl * 1000), 1)

    def get(self, key: str) -> str | None:
        return cast("str | None", self._r.get(self._p + key))

    def set(self, key: str, value: str, *, ttl: float) -> None:
        self._r.set(self._p + key, value, px=self._px(ttl))

    def add(self, key: str, value: str, *, ttl: float) -> bool:
        return bool(self._r.set(self._p + key, value, nx=True, px=self._px(ttl)))

    def delete(self, key: str) -> None:
        self._r.delete(self._p + key)

    def incr(self, key: str, *, ttl: float, by: int = 1) -> int:
        return int(self._incr(keys=[self._p + key], args=[self._px(ttl), by]))

    def incr_within(self, key: str, *, ttl: float, by: int, limit: int) -> int | None:
        value = self._incr_within(keys=[self._p + key], args=[self._px(ttl), by, limit])
        return None if value is None else int(value)

    def flush(self) -> None:
        """이 이름공간의 캐시 키를 모두 지운다(시험 정리용)."""
        for key in self._r.scan_iter(f"{self._p}*"):
            self._r.delete(key)
