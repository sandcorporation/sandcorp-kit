"""테넌트별 한도 값 — 쓰기 `set_limit`·읽기 `effective`(spec/modules/usage.md 「테넌트별 값」).

규칙의 모양(범위·측정값·창)은 배포 선언이고 **값**(`limit`·`mode`·`enabled`)만 테넌트마다 바꾼다.
읽기 순서는 테넌트 행(`UsageLimit`) → 설정 덮어쓰기 → 코드 기본값이고(`rules.applied`), 한도는
호출마다 읽어서 쓰므로 바꾸면 **다음 호출부터** 적용된다.

쓰기는 `set_limit` 하나다 — 누가 쓰나:

- 스코프 `usage.manage` 를 가진 **사람**(세션·OAuth: `kind=user`, `via` 가 `web`·`api`).
- 관리 명령 `kit_usage limit set` 의 `system` 주체(`core.ops.trusted_entry("cli")` 표지).
- AI·MCP·작업·`client` 주체는 `NotPermitted` — 한도를 올려 호출을 풀어 주는 일을 기계가 스스로
  하지 못한다.

한 트랜잭션에서 행 잠금(`SELECT … FOR UPDATE`) → `version + 1` → 감사 한 행(`record_change`,
실패하면 값도 롤백) → 신호 `usage.limit.changed`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from django.db import IntegrityError, transaction

from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotPermitted
from sandcorp_kit.core.integrity import is_violation
from sandcorp_kit.core.ops import TrustedEntry
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.usage.add import lock_to_transient
from sandcorp_kit.usage.errors import LimitConflict, UnknownRule
from sandcorp_kit.usage.models import UsageLimit
from sandcorp_kit.usage.rules import HARD, SOFT, Applied, applied
from sandcorp_kit.usage.signals import limit_changed

READ_SCOPE: Final = "usage.read"
MANAGE_SCOPE: Final = "usage.manage"
METRICS_SCOPE: Final = "usage.metrics"
SCOPES: Final = (READ_SCOPE, MANAGE_SCOPE, METRICS_SCOPE)
ACTION: Final = "usage.limit.changed"
MODES: Final = (HARD, SOFT)
REASON_MAX = 200
_HUMAN_VIA: Final = frozenset({"web", "api"})


@dataclass(frozen=True, slots=True)
class Values:
    """한 규칙의 테넌트 값 — 감사·신호의 `before`·`after`."""

    limit: int
    mode: str
    enabled: bool

    def json(self) -> dict[str, object]:
        return {"limit": self.limit, "mode": self.mode, "enabled": self.enabled}


def _values(entry: Applied) -> Values:
    return Values(entry.rule.limit, entry.rule.mode, entry.enabled)


def effective(rule_key: str) -> Applied:
    """규칙 하나의 지금 값(없는 `key` 는 `UnknownRule`)."""
    for entry in applied():
        if entry.rule.key == rule_key:
            return entry
    raise UnknownRule("그런 규칙이 없다", fields={"rule_key": ["unknown_rule"]})


def _authorize(principal: Principal, entry: TrustedEntry | None) -> str:
    """쓸 수 있는 주체인가 — 이력에 남길 `via` 를 돌려준다."""
    if isinstance(entry, TrustedEntry) and principal.kind == "system":
        return entry.via
    if principal.kind != "user" or principal.via not in _HUMAN_VIA:
        raise NotPermitted("사용 한도 값은 사람과 관리 명령만 바꾼다")
    if principal.tenant_id is not None and principal.tenant_id != current_tenant().pk:
        raise NotPermitted("다른 테넌트의 주체로는 쓸 수 없다")
    require(principal, MANAGE_SCOPE)
    return principal.via


def _checked(limit: object, mode: str | None, enabled: object, reason: object) -> str:
    """입력 검사 — 모아서 `InvalidArgs`. 까닭(비지 않은 글)을 돌려준다."""
    errors: dict[str, list[str]] = {}
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        errors["limit"] = ["invalid"]
    if mode is not None and mode not in MODES:
        errors["mode"] = ["invalid"]
    if not isinstance(enabled, bool):
        errors["enabled"] = ["invalid"]
    text = reason.strip() if isinstance(reason, str) else ""
    if not text or len(text) > REASON_MAX:
        errors["reason"] = ["required" if not text else "too_long"]
    if errors:
        raise InvalidArgs("한도 값이 틀렸다", fields=errors)
    return text


def _lock(rule_key: str) -> UsageLimit | None:
    return UsageLimit.objects.select_for_update().filter(rule_key=rule_key).first()


def _create(rule_key: str, values: Values) -> UsageLimit | None:
    """첫 값 — 세이브포인트 안 `INSERT`. 같은 규칙을 다른 호출이 먼저 만들었으면 `None`."""
    try:
        with transaction.atomic():
            return UsageLimit.objects.create(
                rule_key=rule_key,
                limit=values.limit,
                mode=values.mode,
                enabled=values.enabled,
                version=1,
                updated_at=now(),
            )
    except IntegrityError as error:
        if is_violation(error, UsageLimit, "kit_usage_limit_key"):
            return None
        raise


def set_limit(
    principal: Principal,
    rule_key: str,
    *,
    limit: int,
    mode: str | None = None,
    enabled: bool = True,
    reason: str,
    version: int | None = None,
    entry: TrustedEntry | None = None,
) -> UsageLimit:
    """문맥 테넌트의 규칙 값을 바꾸고 바뀐 행을 돌려준다.

    `mode` 를 생략하면 규칙의 지금 모드를 그대로 쓴다. `version` 은 읽은 값의 판 — 주면 그새 남이
    바꾼 경우 `LimitConflict`(409, 행이 아직 없으면 0). 규칙 `key` 가 없으면 `UnknownRule`, 값이
    틀리면 `InvalidArgs`. 값이 그대로면 쓰지 않고 감사·신호도 없다. 바뀌면 감사 한 행(값과 같은
    트랜잭션)과 신호 `usage.limit.changed`.
    """
    via = _authorize(principal, entry)
    before = _values(effective(rule_key))
    why = _checked(limit, mode, enabled, reason)
    first = Values(limit, mode or before.mode, enabled)  # 행이 아직 없을 때(첫 값)만 이 기본 모드
    outer = current_audit_context()  # 감사 행의 행위자는 쓰는 주체다(요청 문맥은 이어받는다)
    with (
        audit_context(principal, inherit=outer, meta=None if outer is None else outer.meta),
        lock_to_transient(),
        transaction.atomic(),
    ):
        row = _lock(rule_key)
        if row is None:
            if version not in (None, 0):
                raise LimitConflict("한도 값이 그새 바뀌었다")
            row = _create(rule_key, first)
            if row is None:  # 동시에 다른 호출이 먼저 만들었다 — 그 행을 잠그고 같은 길로
                row = _lock(rule_key)
                if row is None:
                    raise LimitConflict("한도 값이 그새 바뀌었다")
                return _update(
                    principal, row, before, _after(row, limit, mode, enabled), why, via, version
                )
            _announce(principal, row, before, first, why, via)
            return row
        # 모드를 생략하면 잠근 이 행의 지금 모드다 — 잠금 전에 읽은 값으로 남의 변경을 덮지 않는다
        return _update(principal, row, before, _after(row, limit, mode, enabled), why, via, version)


def _after(row: UsageLimit, limit: int, mode: str | None, enabled: bool) -> Values:
    return Values(limit, mode or row.mode, enabled)


def _update(
    principal: Principal,
    row: UsageLimit,
    before: Values,
    after: Values,
    reason: str,
    via: str,
    version: int | None,
) -> UsageLimit:
    if version is not None and version != row.version:
        raise LimitConflict("한도 값이 그새 바뀌었다")
    current = Values(row.limit, row.mode, row.enabled)
    if current == after:
        return row
    row.limit, row.mode, row.enabled = after.limit, after.mode, after.enabled
    row.version += 1
    row.updated_at = now()
    row.save(update_fields=["limit", "mode", "enabled", "version", "updated_at"])
    _announce(principal, row, current, after, reason, via)
    return row


def _announce(
    principal: Principal,
    row: UsageLimit,
    before: Values,
    after: Values,
    reason: str,
    via: str,
) -> None:
    """감사 한 행 + 신호(같은 트랜잭션 — 감사가 실패하면 값도 롤백된다)."""
    record_change(
        ACTION,
        target_type=UsageLimit._meta.label,
        target_id=row.pk,
        changes={
            "limit": [before.limit, after.limit],
            "mode": [before.mode, after.mode],
            "enabled": [before.enabled, after.enabled],
        },
        meta={"rule": row.rule_key, "reason": reason, "via": via, "version": row.version},
    )
    limit_changed.send(
        sender=UsageLimit,
        tenant_id=str(row.tenant_id),
        rule=row.rule_key,
        before=before.json(),
        after=after.json(),
        version=row.version,
        by=principal.sub,
    )
