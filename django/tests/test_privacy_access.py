"""접속기록(`AccessLog`) — 추가만 하는 표, 항상 켜진 해시 사슬, 보관 기간 파기와 닻, 점검 보고서."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import models
from django.test import override_settings

from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.privacy import access, review
from sandcorp_kit.privacy.models import AccessChainHead, AccessLog, AccessLogImmutable

pytestmark = pytest.mark.django_db

START = datetime(2026, 3, 3, 10, 0, tzinfo=UTC)  # 화요일 19:00 (Asia/Seoul)


@pytest.fixture
def hanbit() -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant), use_clock(FixedClock(START)):
        yield tenant


def _rows(n: int) -> list[AccessLog]:
    return [access.record("view", target_type="booking.Student", count=1) for _ in range(n)]


def test_rows_chain_from_genesis_and_verify(hanbit: Tenant) -> None:
    rows = _rows(3)
    assert [r.chain_seq for r in rows] == [1, 2, 3]
    assert rows[1].prev_hash == rows[0].row_hash
    assert access.verify() == (3, None)


def test_chain_is_always_on_regardless_of_audit_setting(hanbit: Tenant) -> None:
    with override_settings(
        SANDCORP_KIT={
            **__import__("django.conf").conf.settings.SANDCORP_KIT,
            "AUDIT": {"HASH_CHAIN": False},
        }
    ):
        row = access.record("view")
    assert row.row_hash and row.prev_hash


def test_rows_are_append_only(hanbit: Tenant) -> None:
    row = access.record("export", reason="월말 정산")
    row.reason = "바꿈"
    with pytest.raises(AccessLogImmutable):
        row.save()
    with pytest.raises(AccessLogImmutable):
        row.delete()
    with pytest.raises(AccessLogImmutable):
        AccessLog.objects.update(reason="x")
    with pytest.raises(AccessLogImmutable):
        AccessLog.objects.all().delete()
    with pytest.raises(AccessLogImmutable):
        AccessLog.objects.bulk_update([row], ["reason"])
    with pytest.raises(AccessLogImmutable):
        AccessLog.objects.update_or_create(pk=row.pk, defaults={"reason": "x"})
    assert AccessLog.objects.get(pk=row.pk).reason == "월말 정산"


@pytest.mark.parametrize("how", ["edit", "delete_middle", "delete_last"])
def test_tampering_is_detected(hanbit: Tenant, how: str) -> None:
    _first, second, third = _rows(3)
    raw: models.QuerySet[AccessLog] = models.QuerySet(
        model=AccessLog
    )  # 막아 둔 질의 집합을 건너뛰는 DB 직접 조작
    if how == "edit":
        raw.filter(pk=second.pk).update(count=999)
    elif how == "delete_middle":
        raw.filter(pk=second.pk).delete()
    else:
        raw.filter(pk=third.pk).delete()
    _, broken = access.verify()
    assert broken is not None, how


def test_each_tenant_has_its_own_chain_and_rows(hanbit: Tenant) -> None:
    _rows(2)
    other = Tenant.objects.create(slug="dasom", name="다솜")
    with with_tenant(other):
        first = access.record("view")
        assert first.chain_seq == 1 and AccessLog.objects.count() == 1
        assert access.verify() == (1, None)
    assert AccessLog.objects.count() == 2


def test_repr_and_str_carry_no_reason_or_detail(hanbit: Tenant) -> None:
    row = access.record(
        "reveal", target_type="booking.Student", target_id=7, reason="비밀 사유", detail={"k": "v"}
    )
    assert "비밀 사유" not in repr(row) and "v" not in repr(row).split(":")[-1]
    assert "비밀 사유" not in str(row)


def test_retention_is_one_year_minimum() -> None:
    assert access.retention() == timedelta(days=365)
    for value, days in [("2y", 730), ("18m", 540), ("400d", 400)]:
        with override_settings(SANDCORP_KIT={"PRIVACY": {"ACCESS_LOG_RETENTION": value}}):
            assert access.retention() == timedelta(days=days)
    for bad in ["6m", "364d", "1주", ""]:
        with (
            override_settings(SANDCORP_KIT={"PRIVACY": {"ACCESS_LOG_RETENTION": bad}}),
            pytest.raises(KitConfigError),
        ):
            access.retention()


def test_purge_removes_only_expired_prefix_and_moves_the_anchor(hanbit: Tenant) -> None:
    clock = FixedClock(START)
    with use_clock(clock):
        old = _rows(2)
        clock.advance(400 * 86400)
        recent = _rows(2)
        assert access.purge_expired() == 2
    assert list(AccessLog.objects.order_by("chain_seq").values_list("pk", flat=True)) == [
        r.pk for r in recent
    ]
    head = AccessChainHead.objects.get(pk=access.chain_name(hanbit.pk))
    assert (head.anchor_seq, head.anchor_hash) == (2, old[1].row_hash)
    assert access.verify() == (2, None)  # 닻부터 이어진다
    with use_clock(clock):
        assert access.purge_expired() == 0  # 기간 안의 행은 남는다
        access.record("view")
    assert access.verify() == (3, None)


def test_purge_does_not_hide_tampering_after_the_anchor(hanbit: Tenant) -> None:
    clock = FixedClock(START)
    with use_clock(clock):
        _rows(1)
        clock.advance(400 * 86400)
        keep = _rows(2)
        access.purge_expired()
    models.QuerySet(model=AccessLog).filter(pk=keep[0].pk).update(count=5)
    assert access.verify()[1] is not None


def test_review_flags_bulk_and_off_hours(hanbit: Tenant) -> None:
    clock = FixedClock(START)  # 평일 19:00(업무 시간 밖)
    with use_clock(clock):
        access.record("view", count=1)
        access.record("export", count=5000, reason="전체 백업")
        clock.advance(86400 * 4 - 3600 * 9)  # 토요일 → 주말
        access.record("download", count=2)
        report = review.review(START - timedelta(days=1), START + timedelta(days=10))
    assert report.total == 3 and report.chain_ok
    flags = {f.action: f.flags for f in report.flagged}
    assert flags["export"] == ("bulk", "off_hours")
    assert flags["view"] == ("off_hours",)
    assert "off_hours" in flags["download"]
    assert report.by_action == {"download": 1, "export": 1, "view": 1}


def test_review_settings_errors() -> None:
    for key, value in [("REVIEW_BULK", 0), ("OFFICE_HOURS", "18:00-09:00"), ("OFFICE_HOURS", "x")]:
        with (
            override_settings(SANDCORP_KIT={"PRIVACY": {key: value}}),
            pytest.raises(KitConfigError),
        ):
            review.review()


def _run(*args: str) -> str:
    out = StringIO()
    call_command("kit_privacy", *args, stdout=out)
    return out.getvalue()


def test_command_verify_review_and_purge(hanbit: Tenant) -> None:
    _rows(2)
    assert "ok hanbit 2" in _run("verify")
    assert "hanbit: 기록 2건" in _run("access-review", "--since", "2026-03-01")
    assert '"chain_ok": true' in _run("access-review", "--json", "--since", "2026-03-01")
    assert "hanbit: 파기 0" in _run("purge-access-log", "--tenant", "hanbit")
    assert _run("verify", "--tenant", "nobody") == ""
    models.QuerySet(model=AccessLog).filter(chain_seq=1).update(count=9)
    with pytest.raises(CommandError):
        _run("verify")
    with pytest.raises(CommandError):
        _run("access-review", "--since", "2026-13-40")


def test_access_log_normalizes_nul(hanbit: Tenant) -> None:
    """PostgreSQL `text`·`jsonb` 는 NUL 을 거부한다 — 감사처럼 눈에 보이는 표지로 바꿔 쓴다."""
    row = access.record(
        "export",
        target_type="t\x00",
        target_id="1\x00",
        reason="사유\x00끝",
        detail={"fields": ["a\x00"], "k\x00": "v\x00"},
    )
    stored = AccessLog.objects.get(pk=row.pk)
    assert "\x00" not in repr(
        [stored.target_type, stored.target_id, stored.reason, stored.detail, stored.actor_display]
    )
    assert stored.reason == "사유\\u0000끝" and stored.detail["fields"] == ["a\\u0000"]
    assert access.verify() == (1, None)  # 해시는 바뀐 값으로 — 사슬이 이어진다
