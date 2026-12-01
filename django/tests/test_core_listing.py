"""`ListSpec` 정의 검사와 오류 형식."""

import json

import pytest
from booking.models import Booking, Course, Student
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import FeatureUnavailable, InvalidFilter, error_body
from sandcorp_kit.core.fields import FieldRule
from sandcorp_kit.core.listing import ListSpec, query_params
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

NOBODY = Principal(iss="kit:test", sub="1", kind="user", via="api")


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"fields": ["student__access_code_hash"]}, "secret"),
        ({"fields": ["status"], "filters": {"student__access_code_hash": ["exact"]}}, "secret"),
        ({"fields": ["status"], "sorts": ["student__access_code_hash"]}, "secret"),
        ({"fields": ["nope"]}, "없는 경로"),
        ({"fields": ["status__name"]}, "FK 가 아닌"),
        ({"fields": ["status"], "search": ["course"]}, "글자 필드"),
        ({"fields": ["status"], "filters": {"status": ["icontains"]}}, "모르는 조회"),
        ({"fields": ["status"], "default_sort": ["memo"]}, "sorts 밖"),
    ],
)
def test_definition_errors(kwargs: dict[str, object], message: str) -> None:
    with pytest.raises(ImproperlyConfigured, match=message):
        ListSpec(Booking, **kwargs)  # type: ignore[arg-type]


def test_reverse_relation_is_not_a_column() -> None:
    with pytest.raises(ImproperlyConfigured, match="열이 아닌"):
        ListSpec(Course, fields=["bookings"])


def test_output_always_starts_with_id() -> None:
    assert ListSpec(Booking, fields=["status", "id"]).fields == ("id", "status")


def test_secret_rule_cannot_have_read_scope() -> None:
    with pytest.raises(ValueError, match="read_scope"):
        FieldRule(read_scope="x", secret=True)


def test_unreadable_and_unknown_filter_answer_the_same() -> None:
    spec = ListSpec(Booking, fields=["status"], filters={"student__phone": ["exact"]})

    def body(param: str) -> dict[str, object]:
        with pytest.raises(InvalidFilter) as caught:
            spec.run(NOBODY, {param: "010-0000-1234"})
        response = caught.value.response()
        assert response.status_code == 400
        loaded: dict[str, object] = json.loads(response.content)
        return loaded

    hidden, unknown = body("filter[student__phone]"), body("filter[student__nope]")
    assert hidden["error"] == unknown["error"] == "invalid_filter"
    assert hidden["message"] == unknown["message"]
    assert hidden["fields"] == {"filter[student__phone]": ["invalid_filter"]}
    assert unknown["fields"] == {"filter[student__nope]": ["invalid_filter"]}


@pytest.mark.django_db
def test_items_carry_relation_values() -> None:
    tenant = Tenant.objects.create(slug="a", name="a")
    with with_tenant(tenant):
        course = Course.objects.create(name="수학 1반")
        student = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        booking = Booking.objects.create(course=course, student=student, memo="첫 수업")
        page = ListSpec(Booking, fields=["memo", "course", "course__name"]).run(NOBODY, {})
    assert page == {
        "items": [
            {"id": booking.pk, "memo": "첫 수업", "course": course.pk, "course__name": "수학 1반"}
        ],
        "total": 1,
        "page": 1,
        "page_size": 50,
    }


def test_repeated_query_param_is_rejected() -> None:
    request = RequestFactory().get("/", {"sort": ["status", "memo"], "q": "a"})
    with pytest.raises(InvalidFilter) as caught:
        query_params(request)
    assert caught.value.fields == {"sort": ["invalid_filter"]}


def test_error_body_shape() -> None:
    assert error_body("invalid_args", "틀림", fields={"x": ["required"]}) == {
        "error": "invalid_args",
        "message": "틀림",
        "fields": {"x": ["required"]},
    }
    assert error_body("not_found", "없다") == {
        "error": "not_found",
        "message": "없다",
        "fields": {},
    }
    with pytest.raises(ValueError, match="고정 키"):
        error_body("x", "y", extra={"error": "z"})


def test_feature_unavailable_names_module() -> None:
    response = FeatureUnavailable("sheets").response()
    assert response.status_code == 501
    assert json.loads(response.content) == {
        "error": "feature_unavailable",
        "message": "sheets 모듈이 설치되지 않았다",
        "fields": {},
        "module": "sheets",
    }


@pytest.mark.django_db
def test_default_sort_on_unreadable_field_orders_http_list() -> None:
    """읽지 못하는 필드의 기본 정렬은 빠진다 — 순서로 비공개 값의 대소가 새지 않는다(#67-1)."""
    tenant = Tenant.objects.create(slug="a", name="a")
    spec = ListSpec(Student, fields=["name"], sorts=["phone"], default_sort=["phone"])
    with with_tenant(tenant):
        first = Student.objects.create(name="가", phone="010-0000-0009")
        second = Student.objects.create(name="나", phone="010-0000-0001")
        page = spec.run(NOBODY, {})
    assert [row["id"] for row in page["items"]] == [first.pk, second.pk]  # type: ignore[typeddict-item]
