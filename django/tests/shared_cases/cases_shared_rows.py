"""`tests/shared.py` 의 시험용 사례(`test_shared_rows.py` 가 하위 pytest 로 돌린다) — 파일 이름이
`test_` 로 시작하지 않아 본 시험 수집에는 들지 않는다."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from django.db import connection

from sandcorp_kit.core.models import Tenant
from tests.shared import shared_fixture


@dataclass
class Rows:
    tenant: Tenant
    note: str


def _build() -> Rows:
    return Rows(Tenant.objects.create(slug="shared-a", name="공유"), "처음")


@contextmanager
def _enter(rows: Rows) -> Iterator[Rows]:
    yield rows


rows = shared_fixture(_build, _enter, name="rows")


def test_one_sees_the_shared_row_and_changes_only_its_copy(rows: Rows) -> None:
    assert Tenant.objects.filter(slug="shared-a").count() == 1
    rows.note = "바뀜"
    rows.tenant.name = "메모리만 바뀜"
    Tenant.objects.create(slug="only-this-test", name="이 시험만")  # 세이브포인트로 롤백된다


def test_two_gets_a_fresh_copy_and_not_the_other_tests_rows(rows: Rows) -> None:
    assert (rows.note, rows.tenant.name) == ("처음", "공유")
    assert not Tenant.objects.filter(slug="only-this-test").exists()
    Tenant.objects.filter(slug="shared-a").update(name="DB 에서 바뀜")  # 롤백된다
    assert Tenant.objects.get(slug="shared-a").name == "DB 에서 바뀜"


def test_three_sees_the_rows_back_as_built(rows: Rows) -> None:
    assert Tenant.objects.get(slug="shared-a").name == "공유"


def test_four_without_shared_rows_sees_none(db: None) -> None:
    assert not Tenant.objects.filter(slug="shared-a").exists()


@pytest.mark.django_db(transaction=True)
def test_five_transactional_builds_its_own(rows: Rows) -> None:
    assert Tenant.objects.filter(slug="shared-a").count() == 1  # 시험 몫으로 새로 만든 것


def test_six_leaks_a_committed_write_and_is_caught(rows: Rows) -> None:
    from django.db import transaction

    def other_connection() -> None:
        from django.db import connections
        from django.db.utils import load_backend

        default = connections["default"]
        settings_dict = dict(default.settings_dict)
        wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, "leak")
        try:
            with wrapper.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO kit_core_tenant (id, slug, name, status, settings) "
                    "VALUES ('leaked-id', 'leaked', '새어 나감', 'active', '{}')"
                )
        finally:
            wrapper.close()

    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 별도 연결로 쓸 수 없다")
    assert transaction.get_connection().in_atomic_block
    other_connection()


def test_seven_cleans_up_the_leak_without_shared_rows(db: None) -> None:
    from django.db import connections
    from django.db.utils import load_backend

    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 별도 연결로 쓸 수 없다")
    # 공유를 쓰지 않는 시험 앞에서는 공유가 닫힌다 — 새어 나간 행을 지워도 지문과 무관하다.
    default = connections["default"]
    settings_dict = dict(default.settings_dict)
    wrapper = load_backend(settings_dict["ENGINE"]).DatabaseWrapper(settings_dict, "cleanup")
    try:
        with wrapper.cursor() as cursor:
            cursor.execute("DELETE FROM kit_core_tenant WHERE slug = 'leaked'")
    finally:
        wrapper.close()
    assert not Tenant.objects.filter(slug__in=["shared-a", "leaked"]).exists()


def test_eight_reopens_the_shared_rows_from_scratch_after_the_failure(rows: Rows) -> None:
    assert Tenant.objects.filter(slug="shared-a").count() == 1
    assert not Tenant.objects.filter(slug="leaked").exists()
    assert (rows.note, rows.tenant.name) == ("처음", "공유")
