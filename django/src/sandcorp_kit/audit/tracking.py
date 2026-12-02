"""`track(model, fields=…, exclude=…, label=…)` — 저장·삭제 때 바뀐 필드를 감사에 남긴다.

- 기본 거부: `fields` 로 선언한 열만 남긴다. `fields` 가 없거나 비면 시작 오류, `exclude` 는 선언한
  필드 안에서만 뺀다(밖의 이름이면 시작 오류). 모델에 열을 더해도 선언하기 전에는 기록되지 않는다.

- 행동 이름 `<label>.created` · `<label>.updated` · `<label>.deleted`, 대상 `(label, pk)`.
- `changes` 는 `{필드: [이전, 이후]}` — 바뀐 필드만. 만들 때 이전은 null, 지울 때 이후는 null.
- `secret` 필드는 값 대신 `["***", "***"]`.
- 이전 값은 저장 직전에 DB 에서 한 번 읽는다(질의 1회). `update_fields` 가 있으면 그 필드만 본다.
- 대량 `update()`·`bulk_*` 는 신호가 없으니 서비스 함수가 `record_change` 로 남긴다.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db import models
from django.db.models.signals import post_delete, post_save, pre_save

from sandcorp_kit.audit.record import JSONValue, jsonable, record_change
from sandcorp_kit.core.fields import is_secret, pii_kind, pii_policy
from sandcorp_kit.core.logs import MASK

_BEFORE_ATTR = "_kit_audit_before"


@dataclass(frozen=True, slots=True)
class Tracked:
    model: type[models.Model]
    label: str
    fields: tuple[models.Field[object, object], ...]


_by_model: dict[type[models.Model], Tracked] = {}
_by_label: dict[str, Tracked] = {}


def track(
    model: type[models.Model],
    fields: Sequence[str] | None = None,
    exclude: Iterable[str] = (),
    label: str | None = None,
) -> None:
    """모델을 추적한다. 선언한 `fields` 만 남긴다(기본 거부). 앱 `ready()` 에서 부른다."""
    label = label or model._meta.model_name or model.__name__.lower()
    if label in _by_label and _by_label[label].model is not model:
        raise ImproperlyConfigured(f"감사 label {label!r} 이 두 모델에 쓰였다")
    if not fields:
        raise ImproperlyConfigured(
            f"track({model.__name__}): 남길 열을 fields=[...] 로 선언해야 한다(기본 거부)"
        )
    names = list(fields)
    skipped = set(exclude)
    if stray := sorted(skipped - set(names)):
        raise ImproperlyConfigured(
            f"track({model.__name__}): exclude {stray} 는 fields 에 선언하지 않은 필드다"
        )
    chosen = []
    for name in names:
        if name in skipped:
            continue
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist as error:
            raise ImproperlyConfigured(f"track({model.__name__}): 필드 {name!r} 가 없다") from error
        if not getattr(field, "concrete", False) or getattr(field, "many_to_many", False):
            raise ImproperlyConfigured(f"track({model.__name__}): {name!r} 는 열이 아니다")
        chosen.append(field)
    if not chosen:
        raise ImproperlyConfigured(
            f"track({model.__name__}): exclude 가 fields 를 모두 덮어 남는 열이 없다"
        )
    tracked = Tracked(model, label, tuple(chosen))  # type: ignore[arg-type]
    _by_model[model] = _by_label[label] = tracked
    uid = f"kit_audit.track.{label}"
    pre_save.connect(_before_save, sender=model, weak=False, dispatch_uid=uid)
    post_save.connect(_after_save, sender=model, weak=False, dispatch_uid=uid)
    post_delete.connect(_after_delete, sender=model, weak=False, dispatch_uid=uid)


def tracked_by_label(label: str) -> Tracked | None:
    return _by_label.get(label)


def label_of(model: type[models.Model]) -> str:
    tracked = _by_model.get(model)
    return tracked.label if tracked else (model._meta.model_name or model.__name__.lower())


def _value(field: models.Field[object, object], raw: object) -> JSONValue:
    return jsonable(field.to_python(raw))


def _shown(
    model: type[models.Model], field: models.Field[object, object], value: JSONValue
) -> JSONValue:
    """기록에 남길 값. `secret` 필드는 값을 남기지 않고, 개인정보 표시 필드는 마스킹해 남긴다
    (privacy 앱이 있을 때 — 감사 행에 원문이 없어야 파기 뒤에도 기록을 둘 수 있다)."""
    if is_secret(model, field.name):
        return MASK
    kind, policy = pii_kind(model, field.name), pii_policy()
    if kind is None or policy is None or value is None or value == "":
        return value
    return jsonable(policy.mask(kind, value))


def _before_save(sender: type[models.Model], instance: models.Model, **kwargs: object) -> None:
    tracked = _by_model[sender]
    if instance._state.adding or instance.pk is None:
        setattr(instance, _BEFORE_ATTR, None)
        return
    using = str(kwargs.get("using") or "default")
    attnames = [f.attname for f in tracked.fields]
    # 저장 쪽(`TenantScoped.save`)이 테넌트를 검사한다. 여기서는 pk 의 지금 값만 읽는다.
    base = sender._base_manager.using(using)  # check_tenancy: allow — 이전 값 읽기
    row = base.filter(pk=instance.pk).values(*attnames).first()
    setattr(instance, _BEFORE_ATTR, row)


def _after_save(
    sender: type[models.Model], instance: models.Model, created: bool, **kwargs: object
) -> None:
    tracked = _by_model[sender]
    before: dict[str, object] | None = getattr(instance, _BEFORE_ATTR, None)
    update_fields = kwargs.get("update_fields")
    only = None if update_fields is None else set(update_fields)  # type: ignore[call-overload]
    changes: dict[str, list[JSONValue]] = {}
    for field in tracked.fields:
        if only is not None and field.name not in only and field.attname not in only:
            continue
        after = _value(field, getattr(instance, field.attname))
        if before is None:
            prior: JSONValue = MASK if is_secret(sender, field.name) else None
            changes[field.name] = [prior, _shown(sender, field, after)]
            continue
        prior = _value(field, before.get(field.attname))
        if prior != after:
            changes[field.name] = [_shown(sender, field, prior), _shown(sender, field, after)]
    if not changes:
        return
    action = "created" if before is None else "updated"
    _write(tracked, instance, action, changes, str(kwargs.get("using") or "default"))


def _after_delete(sender: type[models.Model], instance: models.Model, **kwargs: object) -> None:
    tracked = _by_model[sender]
    changes: dict[str, list[JSONValue]] = {}
    for field in tracked.fields:
        secret = is_secret(sender, field.name)
        prior = _shown(sender, field, _value(field, getattr(instance, field.attname)))
        changes[field.name] = [prior, MASK if secret else None]
    _write(tracked, instance, "deleted", changes, str(kwargs.get("using") or "default"))


def _write(
    tracked: Tracked,
    instance: models.Model,
    action: str,
    changes: dict[str, list[JSONValue]],
    using: str,
) -> None:
    record_change(
        f"{tracked.label}.{action}",
        target_type=tracked.label,
        target_id=instance.pk,
        changes={k: (v[0], v[1]) for k, v in changes.items()},
        tenant_id=getattr(instance, "tenant_id", None),
        using=using,
    )
