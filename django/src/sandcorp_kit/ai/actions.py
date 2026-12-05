"""승인 큐의 실행 단위 — `@action`(spec/modules/ai.md 「Action」).

```python
@action("inquiry.reply", scope="inquiry.reply", target=inquiry_of, draft_field="body")
def reply(ctx: ActionContext, payload: Payload) -> JSON:
    return services.answer(ctx.principal, ..., idempotency_key=ctx.execution_key)
```

- `execute` 는 같은 `execution_key` 로 다시 불려도 외부 효과가 한 번이어야 한다(임대가 끝난
  `executing` 제안을 워커가 같은 키로 다시 부른다). 알림은 `idempotency_key=ctx.execution_key`.
- `target(payload)` 는 제안이 가리키는 행(없으면 None). 실행 직전 판(`version_of`)이 만들 때와
  다르면 `target_changed`.
- `draft_field` 는 사람이 승인 때 고친 초안(`draft_text`)이 들어갈 payload 키.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db import models

from sandcorp_kit.ai.providers import JSON
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.encfields import EncryptedField, Unreadable
from sandcorp_kit.core.ext.registry import Registry, code_identity
from sandcorp_kit.core.models import Tenant, TenantScoped
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.core.scopes import is_scope

if TYPE_CHECKING:
    from sandcorp_kit.ai.models import Proposal

Payload = dict[str, JSON]
Approval = Literal["human"]


@dataclass(frozen=True, slots=True)
class ActionContext:
    # 실행 주체(kind=ai): 스코프는 근원의 실효 스코프.
    principal: Principal
    # 멱등 키 = 제안 id. 외부 효과에 그대로 넘긴다.
    execution_key: str
    proposal: Proposal


Execute = Callable[[ActionContext, Payload], JSON]
TargetOf = Callable[[Payload], models.Model | None]
Preview = Callable[[Payload], JSON]


@dataclass(frozen=True, slots=True)
class Action:
    key: str
    scope: str
    execute: Execute
    target: TargetOf | None = None
    preview: Preview | None = None
    # "human" 이면 규칙 mode 가 auto 여도 사람 승인(K20). mcp·manual 제안은 언제나 사람 승인.
    approval: Approval | None = None
    draft_field: str | None = None
    description: str = ""

    def target_of(self, payload: Payload) -> models.Model | None:
        return None if self.target is None else self.target(payload)

    def shown(self, payload: Payload) -> JSON:
        return payload if self.preview is None else self.preview(payload)


def _validate(key: str, entry: Action) -> None:
    if key != entry.key:
        raise ImproperlyConfigured(f"action 키 {key!r} 와 {entry.key!r} 가 다르다")
    if not is_scope(entry.scope):
        raise ImproperlyConfigured(f"action {entry.key}: 구체 스코프가 아니다 {entry.scope!r}")


# 동작 키 → 동작. 같은 키·같은 실행 함수(모듈 재적재)면 갱신, 다르면 겹침.
ACTIONS: Registry[str, Action] = Registry(
    "ai.actions",
    identity=lambda entry: (entry.key, code_identity(entry.execute)),
    validate=_validate,
)


def register(entry: Action) -> Action:
    return ACTIONS.register(entry.key, entry)


def action(
    key: str,
    *,
    scope: str,
    target: TargetOf | None = None,
    preview: Preview | None = None,
    approval: Approval | None = None,
    draft_field: str | None = None,
) -> Callable[[Execute], Execute]:
    def wrap(execute: Execute) -> Execute:
        register(
            Action(
                key=key,
                scope=scope,
                execute=execute,
                target=target,
                preview=preview,
                approval=approval,
                draft_field=draft_field,
                description=(execute.__doc__ or "").strip(),
            )
        )
        return execute

    return wrap


class UnknownAction(LookupError):
    pass


def find(key: str) -> Action:
    found = ACTIONS.get(key)
    if found is None:
        raise UnknownAction(key)
    return found


def all_actions() -> list[Action]:
    return sorted(ACTIONS.values(), key=lambda a: a.key)


def fetch_target[M: models.Model](model: type[M], pk: object) -> M | None:
    """제안 대상 행 하나. 문맥 테넌트 밖이면 None(없는 것과 같다).

    `TenantScoped` 는 `get_scoped`. `tenant` FK 가 있는 비 TenantScoped(spec/modules/core.md
    「tenant FK 가 있는 비 TenantScoped」)는 문맥 테넌트 행과 전역 행(tenant 비움)만 본다.
    """
    if issubclass(model, TenantScoped):
        try:
            return get_scoped(model, pk)
        except model.DoesNotExist:
            return None
    rows = model._default_manager.filter(pk=pk)
    try:
        field = model._meta.get_field("tenant")
    except FieldDoesNotExist:
        return rows.first()
    if getattr(field, "related_model", None) is not Tenant:
        return rows.first()
    own = models.Q(tenant_id=current_tenant().pk)
    if field.null:
        own |= models.Q(tenant__isnull=True)
    return rows.filter(own).first()


def _column(field: models.Field[Any, Any], row: models.Model) -> str:
    """열 하나의 판 값. 봉인한 열은 풀어 쓴다 — 직렬화 값은 봉인할 때마다 달라 판이 흔들린다
    (해시만 판에 남는다; 풀 수 없는 값은 원본 암호문)."""
    if isinstance(field, EncryptedField):
        plain = field.value_from_object(row)
        return plain.raw if isinstance(plain, Unreadable) else str(plain)
    return field.value_to_string(row)


def version_of(obj: models.Model | None) -> str:
    """대상의 판. `version` 필드 → `updated_at` → 열 값 전체의 해시(어느 열이 바뀌어도 다르다)."""
    if obj is None:
        return ""
    fresh = fetch_target(type(obj), obj.pk)
    if fresh is None:
        return "gone"
    version = getattr(fresh, "version", None)
    if isinstance(version, int):
        return f"v{version}"
    updated = getattr(fresh, "updated_at", None)
    if isinstance(updated, datetime):
        return updated.isoformat()
    values: Mapping[str, object] = {
        f.attname: _column(f, fresh) for f in fresh._meta.concrete_fields
    }
    return "h" + hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:32]
