"""수신 거부 정규화·병합(M0.2 ⑥ 「옮기기」·입구 표 `OptOut` 쓰기·대조, Y11)."""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings

from sandcorp_kit.core import phone
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.notify import delivery, service
from sandcorp_kit.notify.models import Message, OptOut, OptOutMerge, Template

START = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)  # 10:00 KST
KIT: dict[str, Any] = {  # Any: 설정 덩어리(JSON)
    "TENANCY": "multi",
    "NOTIFY": {"SENDER": "0200000000", "AD_OPT_OUT": "무료거부 0800000000"},
}
MIGRATION = "0004_optout_merge"


@pytest.fixture
def clock() -> Iterator[None]:
    with use_clock(FixedClock(START)):
        yield


@pytest.fixture
def tenant(db: None, clock: None) -> Iterator[Tenant]:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    with override_settings(SANDCORP_KIT=KIT), with_tenant(hanbit):
        Template(key="ad", channel="sms", body="할인", purpose="ad").save()
        Template(
            key="ad_long", channel="sms", body="이번 달 할인 안내입니다. " * 8, purpose="ad"
        ).save()
        Template(
            key="talk",
            channel="alimtalk",
            body="수업 안내",
            kakao_template_code="KA01TP0001",
            kakao_status="approved",
            fallback_template="할인",
        ).save()
        yield hanbit


def _refused(to: str) -> dict[str, bool]:
    """sms·lms·알림톡 대체 발송 각각이 수신 거부로 막혔나."""
    got: dict[str, bool] = {}
    for channel, key in (("sms", "ad"), ("lms", "ad_long")):
        try:
            service.send(key, to=to, consent=True)
            got[channel] = False
        except InvalidArgs as error:
            assert error.fields == {"to": ["opted_out"]}
            got[channel] = True
    original = service.send("talk", to=to)
    Template.objects.filter(key="talk").update(purpose="ad")  # 규칙 전에 만든 옛 광고 템플릿
    got["alimtalk"] = delivery.fall_back(Message.objects.get(pk=original.pk)) is None
    Template.objects.filter(key="talk").update(purpose="info")
    return got


ALL_REFUSED = {"sms": True, "lms": True, "alimtalk": True}


# --- 쓰기 입구 `opt_out` ---


@pytest.mark.parametrize("typed", ["010-0000-0001", "01000000001", "+82 10-0000-0001"])
def test_opt_out_writes_canonical(tenant: Tenant, typed: str) -> None:
    row = service.opt_out(typed)
    assert row.recipient == "+821000000001"
    assert _refused("010 0000 0001") == ALL_REFUSED


def test_opt_out_other_shape_returns_same_row(tenant: Tenant) -> None:
    first = service.opt_out("010-0000-0001")
    again = service.opt_out("+821000000001")
    assert again.pk == first.pk
    assert OptOut.objects.count() == 1


def test_opt_out_keeps_email_as_typed(tenant: Tenant) -> None:
    assert service.opt_out("a@example.com").recipient == "a@example.com"
    assert service.opted_out("a@example.com")
    assert not service.opted_out("b@example.com")


def test_opt_out_keeps_legacy_mobile(tenant: Tenant) -> None:
    """옛 휴대 번호의 거부도 저장·대조한다(새 발송 정책과 무관)."""
    assert service.opt_out("011-000-0001").recipient == "+82110000001"
    assert service.opted_out("0110000001")


@pytest.mark.parametrize(
    ("typed", "reason"),
    [("abc", "chars"), ("010-0000-0001, 010-0000-0002", "multiple"), ("", "empty")],
)
def test_opt_out_rejects_bad_number_before_write(tenant: Tenant, typed: str, reason: str) -> None:
    with pytest.raises(phone.InvalidPhone) as caught:
        service.opt_out(typed)
    assert caught.value.code == "invalid_phone"
    assert caught.value.extra["reason"] == reason
    assert OptOut.objects.count() == 0


def test_model_write_stores_canonical(tenant: Tenant) -> None:
    """`save`·`objects.create` 는 번호를 canonical 로 쓴다(나머지 쓰기 길은 아래 리뷰 10 시험)."""
    assert OptOut.objects.create(recipient="010-0000-0001").recipient == "+821000000001"
    assert OptOut.objects.create(recipient="not a number").recipient == "not a number"


# --- 대조 ---


def test_match_is_channel_free(tenant: Tenant) -> None:
    service.opt_out("010-0000-0001")
    assert _refused("+821000000001") == ALL_REFUSED
    assert _refused("010-0000-0002") == {"sms": False, "lms": False, "alimtalk": False}


def test_unparsed_old_opt_out_still_matches_as_typed(tenant: Tenant) -> None:
    OptOut.objects.create(recipient="x")
    OptOut.objects.filter(recipient="x").update(recipient="010-0000-0001 (집)")
    assert service.opted_out("010-0000-0001 (집)")
    assert not service.opted_out("010-0000-0001")


# --- 병합 이전 ---


def _raw(recipient: str, at: datetime) -> int:
    """옛 모양 그대로 남은 행(정규화 전) — 정규화하는 기본 매니저를 거치지 않고 쓴다."""
    row = OptOut.objects.create(recipient=f"tmp-{recipient}")
    OptOut._base_manager.filter(pk=row.pk).update(recipient=recipient, created_at=at)
    return row.pk


def _merge() -> None:
    state = MigrationLoader(connection).project_state(("kit_notify", MIGRATION))
    module = importlib.import_module(f"sandcorp_kit.notify.migrations.{MIGRATION}")
    module.merge_opt_outs(state.apps, None)


def test_merge_keeps_canonical_row_with_earliest_date(tenant: Tenant) -> None:
    """정규 표기 행이 이미 있고 더 오래된 원문 행이 합쳐질 때(Y11 완료 조건)."""
    day = timedelta(days=1)
    kept = _raw("+821000000001", START)
    _raw("010-0000-0001", START - 3 * day)
    _raw("01000000001", START - day)
    _merge()
    (row,) = OptOut.objects.all()
    assert (row.pk, row.recipient, row.created_at) == (kept, "+821000000001", START - 3 * day)
    log = OptOutMerge.objects.order_by("merged_created_at")
    assert [
        (m.kept_id, m.kept_recipient, m.merged_recipient, m.merged_created_at, m.migration)
        for m in log
    ] == [
        (kept, "+821000000001", "010-0000-0001", START - 3 * day, "kit_notify.0004_optout_merge"),
        (kept, "+821000000001", "01000000001", START - day, "kit_notify.0004_optout_merge"),
    ]
    assert {m.at for m in log} == {START}
    assert _refused("010 0000 0001") == ALL_REFUSED


def test_merge_without_canonical_row_keeps_earliest(tenant: Tenant) -> None:
    first = _raw("010-0000-0001", START - timedelta(days=2))
    _raw("+82 10 0000 0001", START)
    _merge()
    (row,) = OptOut.objects.all()
    assert (row.pk, row.recipient) == (first, "+821000000001")
    assert OptOutMerge.objects.get().merged_recipient == "+82 10 0000 0001"


def test_merge_renames_single_row_and_keeps_unparsed_and_email(tenant: Tenant) -> None:
    _raw("010-0000-0002", START)
    _raw("010-0000-0003, 010-0000-0004", START)
    _raw("a@example.com", START)
    _merge()
    assert sorted(OptOut.objects.values_list("recipient", flat=True)) == [
        "+821000000002",
        "010-0000-0003, 010-0000-0004",
        "a@example.com",
    ]
    assert OptOutMerge.objects.count() == 0
    assert service.opted_out("010-0000-0003, 010-0000-0004")
    assert service.opted_out("a@example.com")


def test_merge_stays_inside_each_tenant(tenant: Tenant) -> None:
    _raw("010-0000-0001", START)
    other = Tenant.objects.create(slug="other", name="다른")
    with with_tenant(other):
        _raw("01000000001", START)
    _merge()
    assert OptOut.objects.get().recipient == "+821000000001"
    with with_tenant(other):
        assert OptOut.objects.get().recipient == "+821000000001"
    assert OptOutMerge.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_merge_migration_is_irreversible() -> None:
    executor = MigrationExecutor(connection)
    try:
        with pytest.raises(IrreversibleError):
            executor.migrate([("kit_notify", "0003_message_default_alias")])
        executor.loader.build_graph()
        assert ("kit_notify", MIGRATION) in executor.loader.applied_migrations
    finally:
        # 되돌릴 수 있는 뒤 마이그레이션(0005~)은 이미 되돌아갔다 — 다음 시험을 위해 끝까지 다시
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes("kit_notify"))


# --- 모든 쓰기 길에서 정규화(리뷰 10) ---


def test_get_or_create_with_typed_number_finds_canonical_row(tenant: Tenant) -> None:
    """원문 번호로 `get_or_create` 해도 이미 있는 canonical 행을 찾는다(IntegrityError 아님)."""
    first = service.opt_out("010-0000-0001")
    row, created = OptOut.objects.get_or_create(recipient="010 0000 0001")
    assert (row.pk, created) == (first.pk, False)
    row, created = OptOut.objects.update_or_create(recipient="01000000001")
    assert (row.pk, created) == (first.pk, False)


def test_bulk_create_and_bulk_update_store_canonical(tenant: Tenant) -> None:
    from sandcorp_kit.core.scoped import scoped_bulk_create, scoped_bulk_update

    scoped_bulk_create(OptOut, [OptOut(recipient="010-0000-0001")])
    assert OptOut.objects.get().recipient == "+821000000001"
    rows = list(OptOut.objects.all())  # MySQL 의 bulk_create 는 pk 를 채우지 않는다
    rows[0].recipient = "010-0000-0002"
    scoped_bulk_update(OptOut, rows, ["recipient"])
    assert OptOut.objects.get().recipient == "+821000000002"
    assert service.opted_out("010 0000 0002")


def test_queryset_update_stores_canonical(tenant: Tenant) -> None:
    from sandcorp_kit.core.scoped import scoped_update

    service.opt_out("a@example.com")
    scoped_update(OptOut.objects.all(), recipient="010-0000-0003")
    assert OptOut.objects.get().recipient == "+821000000003"
    assert service.opted_out("01000000003")


def test_queryset_update_refuses_expression_for_recipient(tenant: Tenant) -> None:
    from django.db.models import F

    from sandcorp_kit.core.errors import KitConfigError

    service.opt_out("a@example.com")
    with pytest.raises(KitConfigError):
        OptOut.objects.update(recipient=F("recipient"))
