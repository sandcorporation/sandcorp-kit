"""`kit_perm` 객체 규칙 — `@rule` 짝 등록·`check`·`require`·`filter`."""

from collections.abc import Iterator
from itertools import product

import pytest
from booking.models import Course
from django.core.exceptions import ImproperlyConfigured
from django.db import models

from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.check import ALLOWED, Denied, check, filter, require
from sandcorp_kit.perm.rules import rule, rules_for, unregister
from tests.people import member

SCOPE = "course.update"


def _user(m: Membership, *scopes: str) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=frozenset(scopes),
    )


@pytest.fixture
def own_course_rule() -> Iterator[None]:
    @rule(SCOPE, Course)
    class InstructorOnly:
        @staticmethod
        def test(principal: Principal, course: Course) -> bool:
            return course.instructor_id == principal.membership_id

        @staticmethod
        def filter(principal: Principal, qs: models.QuerySet[Course]) -> models.QuerySet[Course]:
            return qs.filter(instructor_id=principal.membership_id)

    yield
    unregister(SCOPE, Course, "own_course_rule.<locals>.InstructorOnly")
    assert rules_for(SCOPE, Course) == []


def test_rule_needs_both_halves() -> None:
    with pytest.raises(ImproperlyConfigured, match="filter"):

        @rule(SCOPE, Course)
        class OnlyTest:
            @staticmethod
            def test(principal: Principal, course: Course) -> bool:
                return True

    with pytest.raises(ImproperlyConfigured, match="test"):

        @rule(SCOPE, Course)
        class OnlyFilter:
            @staticmethod
            def filter(principal: Principal, qs: models.QuerySet[Course]) -> object:
                return qs

    with pytest.raises(ImproperlyConfigured, match="구체 스코프"):
        rule("course.*", Course)
    assert rules_for(SCOPE, Course) == []


def _course(tenant: Tenant, teacher: Membership | None) -> Course:
    """수업 하나. 강사가 다른 테넌트면 저장이 거부하므로(#64) 옛 데이터처럼 base 매니저로 심는다."""
    same = teacher is None or teacher.tenant_id == tenant.pk
    with with_tenant(tenant):
        course = Course.objects.create(name="반", instructor=teacher if same else None)
    if not same:
        Course._base_manager.filter(pk=course.pk).update(instructor=teacher)
        course.refresh_from_db()
    return course


@pytest.mark.django_db
@pytest.mark.usefixtures("own_course_rule")
def test_rule_runs_after_scope_before_tenant() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    byeol = Tenant.objects.create(slug="byeol", name="별")
    kim, lee = member(hanbit, "kim"), member(hanbit, "lee")
    with with_tenant(hanbit):
        mine = Course.objects.create(name="수학", instructor=kim)
    foreign = _course(byeol, kim)  # 옛 데이터 — 테넌트 검사가 마지막 방어선

    assert check(_user(kim, SCOPE), SCOPE, mine) is ALLOWED
    assert check(_user(lee, SCOPE), SCOPE, mine) == Denied("rule")
    assert check(_user(lee), SCOPE, mine) == Denied("scope")  # 스코프가 먼저
    assert check(_user(kim, SCOPE), SCOPE, foreign) == Denied("tenant")
    assert check(_user(lee, SCOPE), SCOPE) is ALLOWED  # 객체 없이는 규칙을 부르지 않는다


@pytest.mark.django_db
@pytest.mark.usefixtures("own_course_rule")
def test_rule_denial_is_recorded() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    kim, lee = member(hanbit, "kim"), member(hanbit, "lee")
    with with_tenant(hanbit):
        course = Course.objects.create(name="수학", instructor=kim)
    p = _user(lee, SCOPE)
    with (
        with_tenant(hanbit),
        audit_context(p, request_id="rule-deny"),
        pytest.raises(InsufficientScope),
    ):
        require(p, SCOPE, course)
    event = AuditEvent.objects.get(request_id="rule-deny")
    assert (event.kind, event.action, event.meta["reason"]) == ("security", SCOPE, "rule")
    assert (event.target_type, event.target_id) == ("course", str(course.pk))


@pytest.mark.django_db
@pytest.mark.usefixtures("own_course_rule")
def test_filter_matches_check_for_every_pair() -> None:
    """속성 시험 — 주체 × 객체 모든 짝에서 `filter` 와 `check` 가 같은 답."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    byeol = Tenant.objects.create(slug="byeol", name="별")
    kim, lee, park = member(hanbit, "kim"), member(hanbit, "lee"), member(byeol, "park")
    courses: list[Course] = []
    for tenant, teacher in product([hanbit, byeol], [kim, lee, park, None]):
        courses.append(_course(tenant, teacher))
    principals = [_user(m, *s) for m, s in product([kim, lee, park], [(), (SCOPE,), ("course.*",)])]

    everything = Course._base_manager.all()  # check_tenancy: allow — 테넌트는 filter 가 거른다
    for p in principals:
        allowed = {c.pk for c in courses if check(p, SCOPE, c)}
        assert set(filter(p, SCOPE, everything).values_list("pk", flat=True)) == allowed, p


@pytest.mark.django_db
def test_filter_without_rule_keeps_scope_and_tenant() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    byeol = Tenant.objects.create(slug="byeol", name="별")
    kim = member(hanbit, "kim")
    with with_tenant(hanbit):
        mine = Course.objects.create(name="수학")
    with with_tenant(byeol):
        Course.objects.create(name="영어")
    everything = Course._base_manager.all()  # check_tenancy: allow — 테넌트는 filter 가 거른다

    assert list(filter(_user(kim, "course.read"), "course.read", everything)) == [mine]
    assert list(filter(_user(kim), "course.read", everything)) == []
