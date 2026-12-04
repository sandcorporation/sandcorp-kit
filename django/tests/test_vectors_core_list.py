"""벡터 `spec/vectors/core/list-query.json` — 목록 쿼리와 필드 공개."""

from collections.abc import Iterator

import pytest
from booking.models import Booking, Course, Student
from django.db import models
from django.test import override_settings

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidFilter
from sandcorp_kit.core.fields import field_rule, install_pii_policy, pii_policy
from sandcorp_kit.core.listing import ListSpec
from sandcorp_kit.core.models import Tenant, TenantScoped
from sandcorp_kit.core.principal import Principal
from tests.shared import shared_fixture
from tests.vectors import Case, cases, load

VECTOR = load("core/list-query.json")
MODELS: dict[str, type[TenantScoped]] = {"booking": Booking, "course": Course, "student": Student}
FIXTURE_KEYS = (("students", Student), ("courses", Course), ("bookings", Booking))

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _without_privacy() -> Iterator[None]:
    """이 벡터는 M0 필드 공개만 본다 — 개인정보 마스킹(privacy)은 `tests/test_privacy_*` 가 본다."""
    previous = pii_policy()
    install_pii_policy(None)
    yield
    install_pii_policy(previous)


def test_field_rules_match_models() -> None:
    """벡터가 전제하는 필드 규칙이 데모 모델의 선언과 같다."""
    rules = VECTOR["fixtures"]["field_rules"]
    for dotted, expected in rules.items():
        model_name, field_name = dotted.split(".")
        rule = field_rule(MODELS[model_name], field_name)
        assert {"read_scope": rule.read_scope, "secret": rule.secret} == {
            "read_scope": expected.get("read_scope"),
            "secret": expected.get("secret", False),
        }
        assert expected.keys() <= {"read_scope", "secret"}


class World:
    def __init__(self) -> None:
        fx = VECTOR["fixtures"]
        self.tenants = {
            n: Tenant.objects.create(slug=t["slug"], name=n) for n, t in fx["tenants"].items()
        }
        self.rows: dict[str, TenantScoped] = {}
        self.names: dict[tuple[type[models.Model], object], str] = {}
        for key, model in FIXTURE_KEYS:
            for name, spec in fx[key].items():
                values = {
                    k: self.rows[v]
                    if isinstance(model._meta.get_field(k), models.ForeignKey)
                    else v
                    for k, v in spec.items()
                    if k != "tenant"
                }
                with with_tenant(self.tenants[spec["tenant"]]):
                    obj = model.objects.create(**values)
                self.rows[name] = obj
                self.names[(model, obj.pk)] = name

    def name(self, model: type[models.Model], pk: object) -> str:
        return self.names[(model, pk)]


world = shared_fixture(World, name="world")


def _spec(name: str) -> ListSpec:
    given = VECTOR["fixtures"]["lists"][name]
    assert given.keys() == {"model", "fields", "search", "filters", "sorts", "group_by"}
    return ListSpec(
        MODELS[given["model"]],
        fields=given["fields"],
        search=given["search"],
        filters=given["filters"],
        sorts=given["sorts"],
        group_by=given["group_by"],
    )


def _key_name(world: World, spec: ListSpec, path: str, value: object) -> object:
    """집계 키 값. FK 면 픽스처 이름으로 바꾼다."""
    model: type[models.Model] = spec.model
    *hops, last = path.split("__")
    for hop in hops:
        related = model._meta.get_field(hop).related_model
        assert isinstance(related, type)
        model = related
    found = model._meta.get_field(last)
    if isinstance(found, models.ForeignKey):
        related = found.related_model
        assert isinstance(related, type) and issubclass(related, models.Model)
        return world.name(related, value)
    return value


@pytest.mark.parametrize("case", cases(VECTOR, {"context", "scopes", "list", "query"}))
def test_list_query_vector(case: Case, world: World) -> None:
    spec = _spec(case["list"])
    principal = Principal(
        iss="kit:test", sub="1", kind="user", via="api", scopes=frozenset(case["scopes"])
    )

    with (
        override_settings(SANDCORP_KIT={"TENANCY": "multi"}),
        with_tenant(world.tenants[case["context"]]),
    ):
        try:
            result = spec.run(principal, case["query"])
        except InvalidFilter as error:
            got: dict[str, object] = {
                "status": error.status,
                "error": error.code,
                "fields": error.fields,
            }
            assert got == case["expect"]
            return

    expect = case["expect"]
    if "groups" in result:
        groups = [
            {
                "key": {k: _key_name(world, spec, k, v) for k, v in g["key"].items()},
                "count": g["count"],
            }
            for g in result["groups"]
        ]
        assert {"status": 200, "groups": groups, "total": result["total"]} == expect
        return
    assert "items" in result
    items = result["items"]
    keys = sorted(set().union(*(item.keys() for item in items)))
    assert all(sorted(item) == keys for item in items)
    got = {
        "status": 200,
        "items": [world.name(Booking, item["id"]) for item in items],
        "total": result["total"],
        "page": result["page"],
        "page_size": result["page_size"],
        "keys": keys,
    }
    assert got == expect
