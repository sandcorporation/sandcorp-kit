"""원문 열람(`reveal`)과 내보내기·다운로드의 사유·접속기록(spec/modules/privacy.md 「해제」).

원문은 `privacy.reveal` 스코프가 있고 이 함수를 거쳐야만 나간다 — 목록·MCP·엑셀·감사·로그·AI 입력은
언제나 마스킹이다(내보내기만 `reveal` 요청 + 스코프 + 사유로 원문을 받는다). 열람마다 접속기록
(`reveal`)과 감사(`privacy.revealed`), 사건 `privacy.data.revealed` 를 남긴다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from django.db import models, transaction

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import build, current_tenant_id, save
from sandcorp_kit.core.encfields import Unreadable, report_unreadable
from sandcorp_kit.core.errors import InvalidArgs, NeedsHuman, NotFound
from sandcorp_kit.core.events import declare_event, emit
from sandcorp_kit.core.fields import can_read, field_rule, pii_kind
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.privacy import access
from sandcorp_kit.privacy.models import AccessLog

SCOPE_REVEAL = "privacy.reveal"
SCOPE_ACCESS_READ = "privacy.read"
# 이름은 `<모듈>.<대상>.<과거형>` 이라 명세의 `privacy.revealed` 를 세 마디로 늘렸다.
REVEALED = declare_event("privacy.data.revealed")
AUDIT_ACTION = "privacy.revealed"
# 주민번호는 언제나 사유가 필요하다(M13 「주민번호」).
ALWAYS_REASON = frozenset({"rrn"})


def require_reason(reason: str) -> str:
    reason = reason.strip()
    if not reason:
        raise InvalidArgs("사유가 필요하다", fields={"reason": ["required"]})
    return reason


def reveal(
    principal: Principal,
    obj: models.Model,
    fields: Sequence[str],
    *,
    reason: str = "",
) -> dict[str, object]:
    """`obj` 의 개인정보 필드 원문. `privacy.reveal` 스코프와 필드 공개가 모두 필요하다.

    개인정보 표시가 없는 필드·없는 필드는 `invalid_args`(`not_pii`). 다른 테넌트의 행은 `NotFound`.
    """
    require(principal, SCOPE_REVEAL, obj)
    model = type(obj)
    names = list(dict.fromkeys(fields))
    if not names:
        raise InvalidArgs("원문을 볼 필드가 필요하다", fields={"fields": ["required"]})
    problems: dict[str, list[str]] = {}
    kinds: dict[str, str] = {}
    for name in names:
        kind = pii_kind(model, name) if _has(model, name) else None
        if kind is None:
            problems[name] = ["not_pii"]
        elif not can_read(model, name, principal.scopes):
            # 필드 공개가 먼저다 — 읽을 수 없는 필드는 있는지도 말하지 않는다.
            problems[name] = ["not_pii"]
        else:
            kinds[name] = kind
    if problems:
        raise InvalidArgs("원문을 볼 수 없는 필드다", fields=problems)
    if (
        ALWAYS_REASON & set(kinds.values())
        or any(field_rule(model, n).reveal_reason for n in names)
        or access.reason_required_for_reveal()
    ):
        reason = require_reason(reason)
    if getattr(obj, "tenant_id", None) != principal.tenant_id and principal.tenant_id is not None:
        raise NotFound("대상이 없다")  # 방어 — `require` 가 이미 거른다
    values = {name: getattr(obj, name) for name in names}
    blocked = {n: v.key_id for n, v in values.items() if isinstance(v, Unreadable)}
    if blocked:
        # 풀 수 없는 값은 원문이 없다 — 표지를 원문처럼 내주지 않고 사람이 키를 복구하게 한다.
        for name, kid in blocked.items():
            report_unreadable(f"{model._meta.label_lower}.{name}", kid, obj.pk)
        raise NeedsHuman(
            "봉인된 값을 풀 수 없다 — 복구 키를 적재한 뒤 다시 연다: "
            + ", ".join(f"{name}(키 {kid})" if kid else name for name, kid in blocked.items())
        )
    with transaction.atomic():
        log = access.record(
            AccessLog.Action.REVEAL,
            target_type=model._meta.label,
            target_id=obj.pk,
            reason=reason,
            detail={"fields": names},
            principal=principal,
        )
        event = build(
            kind=AuditEvent.Kind.CHANGE,
            action=AUDIT_ACTION,
            result=AuditEvent.Result.OK,
            target_type=model._meta.label,
            target_id=obj.pk,
            meta={"fields": names, "access_log": log.pk},
            tenant_id=current_tenant_id(),
        )
        save(event, "default")
        emit(
            REVEALED,
            payload={"model": model._meta.label, "id": str(obj.pk), "fields": [*names]},
            aggregate=obj,
            actor=principal,
        )
    return {k: _plain(v) for k, v in values.items()}


def _has(model: type[models.Model], name: str) -> bool:
    return any(f.name == name and f.concrete for f in model._meta.get_fields())


def _plain(value: object) -> object:
    """원문 값 — `PhoneNumber` 등은 글자로(JSON)."""
    return value if value is None or isinstance(value, (str, int, float, bool)) else str(value)


def on_export(
    principal: Principal,
    model: type[models.Model],
    *,
    count: int,
    pii_fields: Iterable[str],
    reveal_raw: bool,
    reason: str | None,
    action: str = AccessLog.Action.EXPORT,
    detail: Mapping[str, object] | None = None,
) -> AccessLog:
    """개인정보 열이 든 내보내기·다운로드의 입구 — 사유(설정으로 끌 수 있음)·원문 요청 확인 + 기록.

    `reveal_raw` 면 `privacy.reveal` 스코프가 있어야 하고 사유가 필수다. 막히면 아무 행도 남기지
    않고 올린다(403·400).
    """
    names = list(pii_fields)
    if reveal_raw:
        require(principal, SCOPE_REVEAL)
        reason = require_reason(reason or "")
    elif reason is not None and access.reason_required():
        reason = require_reason(reason)
    reason = reason or ""
    extra = {"fields": names, "reveal": reveal_raw, **(detail or {})}
    with transaction.atomic():
        log = access.record(
            action,
            target_type=model._meta.label,
            count=count,
            reason=reason,
            detail=extra,
            principal=principal,
        )
        if reveal_raw:
            event = build(
                kind=AuditEvent.Kind.CHANGE,
                action=AUDIT_ACTION,
                result=AuditEvent.Result.OK,
                target_type=model._meta.label,
                meta={"fields": names, "count": count, "access_log": log.pk, "via": "export"},
                tenant_id=current_tenant_id(),
            )
            save(event, "default")
            emit(
                REVEALED,
                payload={"model": model._meta.label, "count": count, "fields": [*names]},
                actor=principal,
            )
    return log
