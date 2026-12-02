"""감사 문맥 — 누가(주체)·어느 요청(`request_id`)·어디서(`ip`)를 기록에 붙인다.

요청은 `AuditMiddleware` 가 연다. 요청 밖(작업·MCP·가져오기)은 `audit_context(principal)`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from sandcorp_kit.audit.ip import store
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.principal import Principal


@dataclass(slots=True)
class AuditContext:
    request_id: str
    ip: str = ""
    # 요청 주체는 테넌트 미들웨어가 감사 미들웨어 안쪽에서 정하므로 쓸 때 읽는다.
    principal_of: Callable[[], Principal | None] = lambda: None
    # 이 문맥에서 이미 남긴 보안 기록 `(action, reason)` — 같은 거부는 1건(spec 「두 저장 경로」).
    security_seen: set[tuple[str, str]] = field(default_factory=set)
    # 요청이지만 로그인 주체가 없다(익명).
    anonymous_via: str = ""
    # 이 문맥의 모든 기록 `meta` 에 더한다(예: 가져오기의 `import_job`).
    meta: dict[str, object] = field(default_factory=dict)


_current: ContextVar[AuditContext | None] = ContextVar("sandcorp_kit_audit", default=None)


def current_audit_context() -> AuditContext | None:
    return _current.get()


@contextmanager
def enter(ctx: AuditContext) -> Iterator[AuditContext]:
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


@contextmanager
def audit_context(
    principal: Principal | None,
    *,
    request_id: str = "",
    ip: str = "",
    inherit: AuditContext | None = None,
    meta: dict[str, object] | None = None,
) -> Iterator[AuditContext]:
    """요청 밖에서(또는 요청 안에서 주체를 바꿔) 주체를 정한다. `request_id` 가 비면 새 ULID.

    `ip` 는 **줄이기 전** 주소다 — `IP_STORAGE` 를 여기서 적용한다(요청 문맥과 같은 규칙).
    바깥 문맥의 `request_id`·`ip` 를 이어받으려면 `inherit=` 를 쓴다: 그 `ip` 는 이미 줄어든
    값이라 다시 줄이지 않는다(해시를 두 번 하면 같은 요청의 행이 서로 다른 값이 된다).
    """
    if inherit is not None:
        request_id = request_id or inherit.request_id
    ctx = AuditContext(
        request_id=request_id or new_ulid(),
        ip=store(ip) if ip or inherit is None else inherit.ip,
        principal_of=lambda: principal,
        meta=dict(meta or {}),
    )
    with enter(ctx):
        yield ctx


@dataclass(frozen=True, slots=True)
class Actor:
    sub: str
    kind: str
    display: str
    via: str


SYSTEM = Actor(sub="", kind="system", display="", via="job")


def current_actor() -> Actor:
    """문맥의 행위자. 문맥이 없으면 `system`, 요청인데 로그인이 없으면 `anonymous`."""
    ctx = _current.get()
    if ctx is None:
        return SYSTEM
    principal = ctx.principal_of()
    if principal is None:
        return Actor(sub="", kind="anonymous", display="", via=ctx.anonymous_via or "job")
    return Actor(
        sub=principal.sub, kind=principal.kind, display=principal.display, via=principal.via
    )
