"""보안 기록 `SecurityEvent` — 업무 트랜잭션과 **별도 DB 연결**(autocommit)로 바로 쓴다.

업무가 롤백돼도 남는다. 같은 감사 문맥(요청) 안의 같은 `(action, reason)` 은 1건이다.
SQLite 는 다른 연결이 쓰는 동안 잠기므로 같은 연결에 쓴다(시험 전용 DB — 롤백되면 같이 없다).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from django.db import DEFAULT_DB_ALIAS, connections, models
from django.db.utils import load_backend
from django.http import HttpRequest

from sandcorp_kit.audit.context import current_audit_context
from sandcorp_kit.audit.models import AuditChainHead, AuditEvent
from sandcorp_kit.audit.record import build, current_tenant_id, save
from sandcorp_kit.audit.tracking import label_of
from sandcorp_kit.core.errors import InsufficientScope, KitError, TenantError

SECURITY_ALIAS = "kit_audit_security"
# 보안 기록을 남긴 오류에 `(action, reason)` 을 붙여 응답 때 다시 남기지 않는다.
_KEY_ATTR = "kit_audit_security_key"
_separate_writes = 0


def separate_writes() -> int:
    """이 프로세스가 별도 연결로 쓴 횟수. 시험이 롤백되지 않고 남은 행을 치울 때 본다."""
    return _separate_writes


@contextmanager
def security_connection() -> Iterator[str]:
    """쓰기 한 번 동안만 여는 별도 연결의 별칭. 닫고 지운다(시험 DB 지우기를 막지 않게)."""
    default = connections[DEFAULT_DB_ALIAS]
    if default.vendor == "sqlite":
        yield DEFAULT_DB_ALIAS
        return
    global _separate_writes
    _separate_writes += 1
    settings_dict = dict(default.settings_dict)
    wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, SECURITY_ALIAS)
    connections[SECURITY_ALIAS] = wrapper
    try:
        yield SECURITY_ALIAS
    finally:
        wrapper.close()
        del connections[SECURITY_ALIAS]


def record_security(
    action: str,
    reason: str,
    *,
    target: models.Model | None = None,
    meta: Mapping[str, object] | None = None,
    tenant_id: str | None = None,
) -> AuditEvent | None:
    """보안 기록 한 건(`result=denied`). 같은 문맥에서 이미 남긴 `(action, reason)` 이면 None."""
    ctx = current_audit_context()
    if ctx is not None:
        if (action, reason) in ctx.security_seen:
            return None
        ctx.security_seen.add((action, reason))
    event = build(
        kind=AuditEvent.Kind.SECURITY,
        action=action,
        result=AuditEvent.Result.DENIED,
        target_type="" if target is None else label_of(type(target)),
        target_id="" if target is None else target.pk,
        meta={**(meta or {}), "reason": reason},
        tenant_id=tenant_id if tenant_id is not None else current_tenant_id(),
    )
    with security_connection() as alias:
        return save(event, alias)


def refuse[E: KitError](
    error: E,
    action: str,
    reason: str,
    *,
    target: models.Model | None = None,
    meta: Mapping[str, object] | None = None,
) -> E:
    """거부를 보안 기록에 남기고 `error` 를 돌려준다(응답 때 다시 남기지 않게 표시한다)."""
    record_security(action, reason, target=target, meta=meta)
    setattr(error, _KEY_ATTR, (action, reason))
    return error


def deny(
    scope: str, *, target: models.Model | None = None, message: str = "", reason: str = "scope"
) -> InsufficientScope:
    """스코프 거부를 보안 기록에 남기고 올릴 오류를 돌려준다: `raise deny("booking.confirm")`.

    `reason` 은 `check` 의 거부 까닭(`scope`·`tenant`·`rule`)이다.
    """
    return refuse(
        InsufficientScope(message or f"{scope} 스코프가 없다"), scope, reason, target=target
    )


def forget_committed_security_log() -> None:
    """시험 전용. 별도 연결로 커밋된 보안 기록·사슬 머리를 지운다(시험 롤백과 무관하게 남는다).

    시험 트랜잭션이 잡은 행을 건드리지 않게 잠그지 않는 읽기로 pk 를 모은 뒤 pk 로만 지운다.
    """
    with security_connection() as alias:
        events = AuditEvent.objects.using(alias)
        ids = list(events.filter(kind=AuditEvent.Kind.SECURITY).values_list("pk", flat=True))
        heads = AuditChainHead.objects.using(alias)
        chains = list(heads.filter(chain__startswith="security:").values_list("pk", flat=True))
        if ids:
            events.filter(pk__in=ids).delete()
        if chains:
            heads.filter(pk__in=chains).delete()


def on_kit_error(
    sender: type[KitError], request: HttpRequest, error: KitError, **_: object
) -> None:
    """`kit_error_answered` 받는 쪽 — `security` 오류로 끝난 요청을 기록한다."""
    if not error.security:
        return
    key = getattr(error, _KEY_ATTR, None)
    if key is None:
        action = "tenant.resolve" if isinstance(error, TenantError) else "request.denied"
        key = (action, error.code)
    record_security(key[0], key[1], meta={"path": request.path, "method": request.method})
