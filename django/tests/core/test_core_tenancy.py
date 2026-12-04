"""코어 테넌트 — 문맥·ULID·시스템 점검·설정."""

import re

import pytest
from booking.models import Booking, Course
from django.core.checks import run_checks
from django.db import models
from django.test import override_settings
from django.test.utils import isolate_apps

from sandcorp_kit.core.checks import check_models, check_settings, check_tenant_scoped_models
from sandcorp_kit.core.conf import tenancy
from sandcorp_kit.core.context import (
    DEFAULT_TENANT_SLUG,
    current_tenant,
    current_tenant_or_none,
    with_tenant,
)
from sandcorp_kit.core.errors import NoTenantContext
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Tenant, TenantManager, TenantScoped


def test_ulid_shape_and_order() -> None:
    first, second = new_ulid(), new_ulid()
    assert re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", first)
    assert first != second
    assert first[:10] <= second[:10]  # 앞 10자는 밀리초 시각


@pytest.mark.django_db
@override_settings(SANDCORP_KIT={"TENANCY": "multi"})
def test_with_tenant_nests_and_restores() -> None:
    a = Tenant.objects.create(slug="a", name="A")
    b = Tenant.objects.create(slug="b", name="B")
    assert current_tenant_or_none() is None
    with with_tenant(a):
        with with_tenant(b):
            assert current_tenant() == b
        assert current_tenant() == a
    with pytest.raises(NoTenantContext):
        current_tenant()


@pytest.mark.django_db
@override_settings(SANDCORP_KIT={})
def test_single_is_default_and_creates_default_tenant_once() -> None:
    assert tenancy() == "single"
    assert current_tenant() == current_tenant()
    assert Tenant.objects.get().slug == DEFAULT_TENANT_SLUG


@override_settings(SANDCORP_KIT={"TENANCY": "both"})
def test_invalid_tenancy_is_a_system_check_error() -> None:
    assert [e.id for e in check_settings()] == ["kit_core.E003"]
    with pytest.raises(ValueError, match="single 또는 multi"):
        tenancy()


def test_demo_models_pass_system_checks() -> None:
    assert run_checks() == []
    assert check_tenant_scoped_models() == []
    assert Booking._base_manager.__class__ is models.Manager
    assert Course.objects.__class__.__name__ == "TenantManager"


@isolate_apps("booking")
def test_unfiltered_default_manager_is_a_system_check_error() -> None:
    class Loose(TenantScoped):
        everything = models.Manager()

        class Meta:
            app_label = "booking"
            default_manager_name = "everything"

    class Filtered(TenantScoped):
        class Meta:
            app_label = "booking"
            base_manager_name = "objects"

    errors = check_models([Loose, Filtered])
    assert sorted(str(e.id) for e in errors) == ["kit_core.E001", "kit_core.E002", "kit_core.E004"]


@isolate_apps("booking")
def test_second_plain_manager_passes_system_check() -> None:
    """#62 리뷰어 재현 — 기본 매니저 뒤 두 번째 평범한 매니저가 거르지 않는 길을 연다."""

    class Leaky(TenantScoped):
        objects = TenantManager()
        everything = models.Manager()

        class Meta:
            app_label = "booking"

    assert [str(e.id) for e in check_models([Leaky])] == ["kit_core.E004"]
