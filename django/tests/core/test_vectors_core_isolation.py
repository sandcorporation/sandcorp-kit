"""벡터 `spec/vectors/core/tenant-isolation.json` — 우회·교차 FK."""

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext

import pytest
from booking.models import Booking, Course, Student
from django.contrib.auth.models import User
from django.db import models
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs, TenantError
from sandcorp_kit.core.models import Membership, Tenant, TenantScoped
from sandcorp_kit.core.scoped import (
    get_scoped,
    scoped_bulk_create,
    scoped_bulk_update,
    scoped_update,
)
from tests.shared_rows import shared_fixture
from tests.vectors import Case, cases, load

VECTOR = load("core/tenant-isolation.json")
MODELS: dict[str, type[TenantScoped]] = {
    "booking": Booking,
    "course": Course,
    "student": Student,
}

pytestmark = pytest.mark.django_db


class World:
    def __init__(self) -> None:
        fx = VECTOR["fixtures"]
        self.tenants = {
            n: Tenant.objects.create(slug=t["slug"], name=n) for n, t in fx["tenants"].items()
        }
        self.members = {
            n: Membership.objects.create(
                tenant=self.tenants[m["tenant"]], user=User.objects.create(username=m["user"])
            )
            for n, m in fx["memberships"].items()
        }
        self.rows: dict[str, TenantScoped] = {}
        self.names: dict[tuple[type[TenantScoped], object], str] = {}
        for model, key in ((Student, "students"), (Course, "courses"), (Booking, "bookings")):
            for name, spec in fx[key].items():
                with with_tenant(self.tenants[spec["tenant"]]):
                    values = self.resolve(model, {k: v for k, v in spec.items() if k != "tenant"})
                    obj = model.objects.create(**values)
                self.rows[name] = obj
                self.names[(model, obj.pk)] = name

    def resolve(self, model: type[TenantScoped], values: dict[str, object]) -> dict[str, object]:
        """FK 값(`course`·`student`·`tenant` 와 그 `_id`)의 픽스처 이름을 행·pk 로 바꾼다."""
        out: dict[str, object] = {}
        for key, value in values.items():
            field = model._meta.get_field(key)
            if isinstance(field, models.ForeignKey) and isinstance(value, str):
                target: models.Model = (
                    self.tenants[value]
                    if field.name == "tenant"
                    else self.members.get(value) or self.rows[value]
                )
                out[key] = target.pk if key == field.attname else target
            else:
                out[key] = value
        return out

    def ids(self, objs: object) -> list[str]:
        assert not isinstance(objs, str)
        return sorted(self.names[(type(o), o.pk)] for o in objs)  # type: ignore[attr-defined]

    def snapshot(self) -> dict[str, tuple[object, ...]]:
        state: dict[str, tuple[object, ...]] = {}
        for name, obj in self.rows.items():
            model = type(obj)
            row = model._base_manager.filter(pk=obj.pk).values_list().get()
            state[name] = row
        return state

    def count(self) -> int:
        return sum(m._base_manager.count() for m in MODELS.values())


world = shared_fixture(World, name="world")


def run(world: World, case: Case) -> dict[str, object]:
    model = MODELS[case["model"]]
    target = world.rows.get(case.get("target", ""))
    values = world.resolve(model, case.get("values", {}))

    def loaded() -> TenantScoped:
        assert target is not None
        obj = model._base_manager.get(pk=target.pk)
        for key, value in values.items():
            setattr(obj, key, value)
        return obj

    ops: dict[str, Callable[[], dict[str, object]]] = {
        "list": lambda: {"ids": world.ids(model.objects.all())},
        "base_list": lambda: {"ids": world.ids(model._base_manager.all())},
        "get_scoped": lambda: {
            "ids": world.ids([get_scoped(model, target.pk if target else None)])
        },
        "reverse_fk": lambda: {"ids": world.ids(getattr(target, case["relation"]).all())},
        "forward_fk": lambda: {"ids": world.ids([getattr(loaded(), case["relation"])])},
        "join_filter": lambda: {"ids": world.ids(model.objects.filter(**case["filter"]))},
        "queryset_update": lambda: {
            "rows": model.objects.filter(pk=target.pk if target else None).update(**values)
        },
        "bulk_update": lambda: {"rows": model.objects.bulk_update([loaded()], list(values))},
        "scoped_update": lambda: {
            "rows": scoped_update(
                model._base_manager.filter(pk=target.pk if target else None), **values
            )
        },
        "scoped_bulk_update": lambda: {"rows": scoped_bulk_update(model, [loaded()], list(values))},
        "scoped_bulk_update_forged": lambda: {
            "rows": scoped_bulk_update(model, [_forged(model, target, values)], list(values))
        },
        "scoped_bulk_create": lambda: {"rows": len(scoped_bulk_create(model, [model(**values)]))},
        "unscoped": lambda: {"ids": world.ids(model.unscoped(reason=case["reason"]))},
        "save": lambda: _save(loaded()),
        "save_new": lambda: _save(model(**values)),
        "save_forged": lambda: _save(_forged(model, target, values)),
    }
    if case["op"] not in ops:
        pytest.fail(f"벡터에 모르는 op: {case['op']}")
    try:
        return ops[case["op"]]()
    except (TenantError, InvalidArgs) as error:
        return {"error": error.code}
    except models.ObjectDoesNotExist:
        return {"error": "not_found"}


def _forged(
    model: type[TenantScoped], target: TenantScoped | None, values: dict[str, object]
) -> TenantScoped:
    """대상 행의 pk 에 다른 값을 실은 새 객체 — 다른 테넌트 행을 덮어쓰려는 시도."""
    assert target is not None
    obj = model(**values)
    obj.pk = target.pk
    return obj


def _save(obj: TenantScoped) -> dict[str, object]:
    obj.save()
    return {"rows": 1}


@pytest.mark.parametrize(
    "case",
    cases(
        VECTOR,
        {"tenancy", "context", "op", "model", "target", "values", "relation", "filter", "reason"},
    ),
)
def test_tenant_isolation_vector(case: Case, world: World) -> None:
    before, count = world.snapshot(), world.count()
    context: AbstractContextManager[object] = (
        nullcontext() if case["context"] is None else with_tenant(world.tenants[case["context"]])
    )

    with override_settings(SANDCORP_KIT={"TENANCY": case["tenancy"]}), context:
        result = run(world, case)

    expect = dict(case["expect"])
    audited = expect.pop("audited", None)
    if audited is not None:
        assert AuditEvent.objects.filter(action="core.unscoped").count() == audited
        if audited:
            assert AuditEvent.objects.get(action="core.unscoped").meta == {"reason": case["reason"]}
    changed = expect.pop("changed", [])
    created = expect.pop("created", 0)
    assert result == expect
    after = world.snapshot()
    assert sorted(n for n in before if before[n] != after[n]) == changed
    assert world.count() - count == created
