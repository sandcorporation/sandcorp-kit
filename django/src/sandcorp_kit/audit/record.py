"""감사 행 쓰기 — 업무 변경(`record_change`, 업무와 같은 트랜잭션)."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from decimal import Decimal

from django.db import DEFAULT_DB_ALIAS

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.context import current_actor, current_audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.logs import redact

# JSON 으로 저장하고 해시하는 값. 실수는 언어마다 표기가 달라 문자열로 바꾼다.
JSONValue = None | bool | int | str | list["JSONValue"] | dict[str, "JSONValue"]
Changes = Mapping[str, tuple[JSONValue, JSONValue] | list[JSONValue]]

NUL_MARK = "\\u0000"  # 저장하지 못하는 NUL 대신 남기는 눈에 보이는 표지(6글자)


def jsonable(value: object) -> JSONValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, (float, Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in value]
    return str(value)


def build(
    *,
    kind: str,
    action: str,
    result: str,
    target_type: str = "",
    target_id: object = "",
    changes: Changes | None = None,
    meta: Mapping[str, object] | None = None,
    tenant_id: str | None = None,
) -> AuditEvent:
    actor = current_actor()
    ctx = current_audit_context()
    return AuditEvent(
        kind=kind,
        tenant_id=tenant_id,
        at=now(),
        actor_sub=actor.sub,
        actor_kind=actor.kind,
        actor_display=actor.display,
        via=actor.via,
        action=action,
        target_type=target_type,
        target_id="" if target_id in (None, "") else str(target_id),
        changes={k: [jsonable(v[0]), jsonable(v[1])] for k, v in (changes or {}).items()},
        meta=jsonable(redact({**(ctx.meta if ctx is not None else {}), **(meta or {})})),
        request_id="" if ctx is None else ctx.request_id,
        ip="" if ctx is None else ctx.ip,
        result=result,
    )


def _text(value: str) -> str:
    return value.replace("\x00", NUL_MARK)


def without_nul(value: JSONValue) -> JSONValue:
    """문자열(키·값, 중첩 포함)의 NUL 을 `NUL_MARK` 로 바꾼 사본. 목록·객체는 늘 새로 만든다.

    객체의 키는 바꾼 뒤 같은 키가 둘이 되면(NUL 이 든 `"x\\x00"` 과 글자 그대로 `"x\\u0000"`)
    앞에서부터 차례로, 뒤의 것에 `#2`·`#3`… 을 붙여 둘 다 남긴다 — 하나가 말없이 사라지지 않는다."""
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, list):
        return [without_nul(item) for item in value]
    if isinstance(value, dict):
        out: dict[str, JSONValue] = {}
        for key, item in value.items():
            name = _text(key)
            if name in out:
                n = 2
                while f"{name}#{n}" in out:
                    n += 1
                name = f"{name}#{n}"
            out[name] = without_nul(item)
        return out
    return value


_TEXT_FIELDS = (
    "actor_sub",
    "actor_kind",
    "actor_display",
    "via",
    "action",
    "target_type",
    "target_id",
    "request_id",
    "ip",
)


def _clean(event: AuditEvent) -> None:
    for name in _TEXT_FIELDS:
        text = getattr(event, name)
        if isinstance(text, str) and "\x00" in text:
            setattr(event, name, text.replace("\x00", NUL_MARK))
    event.changes = without_nul(event.changes)
    event.meta = without_nul(event.meta)


def save(event: AuditEvent, using: str) -> AuditEvent:
    """감사 행을 쓰는 **유일한** 자리 — `record_change`·`record_security`·MCP 호출 감사가 지난다.

    PostgreSQL 은 `text`·`jsonb` 에 NUL 을 저장하지 못한다(`DataError`). 사용자가 보낸 값(MCP 인자
    키·값, 경로 등)에 든 NUL 이 감사 행을 빠뜨리거나 응답을 500 으로 만들지 않게 여기서 `NUL_MARK`
    로 바꾼다(해시도 바뀐 값으로 낸다 — 아래 `chain.append` 보다 앞)."""
    _clean(event)
    if chain.enabled():
        chain.append(event, using)
    else:
        event.save(using=using, force_insert=True)
    return event


def current_tenant_id() -> str | None:
    tenant = current_tenant_or_none()
    return None if tenant is None else tenant.pk


def record_change(
    action: str,
    *,
    target_type: str,
    target_id: object,
    changes: Changes,
    meta: Mapping[str, object] | None = None,
    tenant_id: str | None = None,
    global_row: bool = False,
    using: str = DEFAULT_DB_ALIAS,
) -> AuditEvent:
    """업무 변경 한 건(`result=ok`). 업무와 같은 연결·트랜잭션에 쓴다 — 롤백되면 같이 없다.

    `track` 이 저장·삭제마다 부른다. 대량 `update()` 는 서비스 함수가 직접 부른다.
    `tenant_id` 를 주지 않으면 문맥 테넌트다. 테넌트에 속하지 않는 전역 행의 변경은
    `global_row=True` 로 문맥 테넌트에 들어가지 않게 한다.
    """
    event = build(
        kind=AuditEvent.Kind.CHANGE,
        action=action,
        result=AuditEvent.Result.OK,
        target_type=target_type,
        target_id=target_id,
        changes=changes,
        meta=meta,
        tenant_id=None
        if global_row
        else tenant_id
        if tenant_id is not None
        else current_tenant_id(),
    )
    return save(event, using)
