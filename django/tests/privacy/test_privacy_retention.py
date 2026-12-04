"""보관 정책·파기 원장(M13) — 기한 지난 정보주체 파기·딸린 것·법정 보관·원장 실패·복원 뒤 재적용."""

from __future__ import annotations

import io
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from booking.models import Booking, Course, Student, StudentAttachment
from booking.retention import NAME, POLICY
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.encfields import blind_q
from sandcorp_kit.core.errors import KitConfigError, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.payments.models import Payment
from sandcorp_kit.privacy import ledger, ledger_fake, retention
from sandcorp_kit.privacy.models import HeldRecord, PurgedSubject, PurgeLog, PurgeWatermark
from sandcorp_kit.privacy.retention import RetentionPolicy
from sandcorp_kit.storage.models import StoredFile
from tests.shared_rows import shared_fixture

TODAY = datetime(2030, 6, 1, 3, 0, tzinfo=UTC)
PHONE, GUARDIAN = "010-1111-2222", "010-3333-4444"


@dataclass
class World:
    hanbit: Tenant
    dasom: Tenant
    old: Student
    fresh: Student
    other: Student
    attachment: StudentAttachment
    payment: Payment


def _file(tenant: Tenant) -> StoredFile:
    return StoredFile.objects.create(
        key=f"{tenant.pk}/student_attachment/01FILE",
        incoming_key=f"{tenant.pk}/_incoming/01FILE",
        name="동의서.pdf",
        size=10,
        content_type="application/pdf",
        sha256="0" * 64,
        owner="1",
        purpose="student_attachment",
        status=StoredFile.Status.READY,
        adapter="fake",
        account_id="default",
        created_at=now(),
    )


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·테넌트는 시험마다 건다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    dasom = Tenant.objects.create(slug="dasom", name="다솜")
    with use_clock(FixedClock(TODAY)):
        with with_tenant(dasom):
            other = Student.objects.create(
                name="다솜 학생", phone="010-9999-0000", ended_on=date(2025, 1, 1)
            )
        with with_tenant(hanbit):
            old = Student.objects.create(
                name="김가람",
                phone=PHONE,
                email="garam@example.com",
                guardian_phone=GUARDIAN,
                ended_on=date(2026, 1, 1),
            )
            fresh = Student.objects.create(
                name="이나래", phone="010-5555-6666", ended_on=date(2029, 1, 1)
            )
            math = Course.objects.create(name="수학 1반")
            booking = Booking.objects.create(
                course=math, student=old, status="confirmed", memo="학부모 상담 필요"
            )
            attachment = StudentAttachment.objects.create(
                student=old, file=_file(hanbit), created_at=now()
            )
            payment = Payment.objects.create(
                order_ref=f"booking:{booking.pk}",
                amount=1000,
                gateway="fake",
                adapter="fake",
                account_id="fake",
                created_at=datetime(2029, 1, 1, tzinfo=UTC),
            )
        return World(hanbit, dasom, old, fresh, other, attachment, payment)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    with use_clock(FixedClock(TODAY)), with_tenant(world.hanbit):
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


def _fresh(student: Student) -> Student:
    return Student._base_manager.get(pk=student.pk)


def test_only_due_subjects_are_anonymized(world: World) -> None:
    with with_tenant(world.hanbit):
        assert retention.run_policy(POLICY, TODAY) == 1
        gone, kept = _fresh(world.old), _fresh(world.fresh)
    assert (gone.name, gone.phone, gone.email) == ("탈퇴 회원", f"purged-{gone.pk}", "")
    assert gone.guardian_phone == "" and gone.guardian_phone_idx == ""
    assert (kept.name, kept.phone) == ("이나래", "010-5555-6666")
    assert not Student.objects.filter(blind_q(Student, "guardian_phone", GUARDIAN)).exists()
    log = PurgeLog.objects.get()
    assert (log.policy, log.count, log.action, log.replay) == (NAME, 1, "anonymize", False)


def test_purge_is_idempotent_and_dry_run_changes_nothing(world: World) -> None:
    with with_tenant(world.hanbit):
        assert retention.run_policy(POLICY, TODAY, dry_run=True) == 1
        assert ledger_fake.LINES == [] and not PurgeLog.objects.exists()
        assert retention.run_policy(POLICY, TODAY) == 1
        assert retention.run_policy(POLICY, TODAY) == 0
    assert len(ledger_fake.LINES) == 1 and PurgeLog.objects.count() == 1


def test_attached_data_goes_with_the_subject(world: World) -> None:
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
        assert not StudentAttachment.objects.filter(pk=world.attachment.pk).exists()
        assert Booking.objects.get(student=world.old).memo == ""
    assert StoredFile.objects.get(pk=world.attachment.file_id).status == "deleted"


def test_ledger_has_no_personal_data(world: World) -> None:
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
    dumped = "\n".join(e.dumps() for e in ledger_fake.LINES)
    for secret in (PHONE, GUARDIAN, "김가람", "garam@example.com", "학부모 상담"):
        assert secret not in dumped
    entry = ledger_fake.LINES[0]
    assert (entry.tenant, entry.model, entry.pk) == (
        world.hanbit.pk,
        "booking.Student",
        str(world.old.pk),
    )
    assert entry.files == (world.attachment.file.key,)


def test_audit_and_event_survive_without_personal_data(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, object]] = []
    original = retention.emit  # type: ignore[attr-defined]

    def spy(name: str, **kwargs: object) -> object:
        seen.append((name, kwargs["payload"]))
        return original(name, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(retention, "emit", spy)
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
    event = AuditEvent.objects.get(action=retention.AUDIT_ACTION)
    assert event.meta == {"policy": NAME, "count": 1}
    payload = {"policy": NAME, "model": "booking.Student", "count": 1}
    assert seen == [("privacy.data.purged", payload)]


def test_ledger_failure_stops_the_purge(world: World) -> None:
    ledger_fake.FakeLedger.fail = True
    try:
        with with_tenant(world.hanbit), pytest.raises(OSError):
            retention.run_policy(POLICY, TODAY)
    finally:
        ledger_fake.FakeLedger.fail = False
    assert _fresh(world.old).phone == PHONE
    assert StudentAttachment.objects.filter(pk=world.attachment.pk).exists()
    assert not PurgeLog.objects.exists() and not PurgedSubject.objects.exists()


def test_other_tenants_are_not_touched(world: World) -> None:
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
    assert _fresh(world.other).name == "다솜 학생"
    with with_tenant(world.dasom):
        assert retention.run_policy(POLICY, TODAY) == 1
    assert _fresh(world.other).name == "탈퇴 회원"
    assert ledger_fake.LINES[0].tenant != ledger_fake.LINES[1].tenant


def test_legal_hold_keeps_payments_until_the_period_ends(world: World) -> None:
    principal = Principal(
        iss="kit",
        sub="u1",
        kind="user",
        via="web",
        user_id="1",
        scopes=frozenset({"privacy.reveal"}),
    )
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
        held = HeldRecord.objects.get()
        assert held.model_label == "kit_payments.Payment" and held.object_id == world.payment.pk
        assert held.hold_until == datetime(2029, 1, 1, tzinfo=UTC) + timedelta(days=5 * 365)
        assert Payment.objects.filter(pk=world.payment.pk).exists()
        assert retention.release_holds(TODAY) == 0
        # 보관 중에는 `privacy.reveal` 이 있어야 읽는다 — 접속기록 한 줄
        assert list(retention.read_held(principal, Payment)) == [Payment.objects.get()]
        nobody = Principal(iss="kit", sub="u2", kind="user", via="web", user_id="2")
        with pytest.raises(NotPermitted):
            retention.read_held(nobody, Payment)
        assert retention.release_holds(datetime(2034, 1, 2, tzinfo=UTC)) == 1
        assert not Payment.objects.filter(pk=world.payment.pk).exists()
        assert not HeldRecord.objects.exists()
    last = ledger_fake.LINES[-1]
    assert (last.model, last.pk, last.action) == (
        "kit_payments.Payment",
        world.payment.pk,
        "delete",
    )


def test_policy_needs_jobs_and_valid_declaration() -> None:
    with pytest.raises(KitConfigError):
        RetentionPolicy("x", Student, basis_field="없는열", period="3y")
    with pytest.raises(KitConfigError):
        RetentionPolicy("x", Student, basis_field="ended_on", period="3 years")
    with pytest.raises(KitConfigError):
        RetentionPolicy("x", Student, basis_field="ended_on", period="3y", action="anonymize")
    with pytest.raises(KitConfigError):
        RetentionPolicy("x", Student, basis_field="ended_on", period="3y", action="shred")


def test_periodic_job_purges_every_policy(world: World) -> None:
    from sandcorp_kit.jobs.registry import get as registered

    job = registered("privacy.retention.purge")
    assert job is not None and job.scope == "tenant"
    with with_tenant(world.hanbit), use_clock(FixedClock(TODAY)):
        from sandcorp_kit.privacy import jobs

        result = jobs.purge_retention(_context(world.hanbit))
    assert result == "purged=1 released=0" and _fresh(world.old).name == "탈퇴 회원"


def _context(tenant: Tenant):  # type: ignore[no-untyped-def]
    from sandcorp_kit.jobs.registry import JobContext

    return JobContext(key="privacy.retention.purge", tenant=tenant, scheduled_for=TODAY, attempt=1)


def _ledger_folder(root: Path) -> Path:
    folder = root / ledger.PREFIX
    folder.mkdir()
    for entry in ledger_fake.LINES:
        with (folder / f"{entry.purged_at[:10]}.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(entry.dumps() + "\n")
    return root


def _readiness() -> tuple[int, str]:
    response = Client().get("/readyz")
    return response.status_code, response.json()["checks"]["privacy"]


def test_restore_is_not_ready_until_purges_are_reapplied(world: World, tmp_path: Path) -> None:
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
    folder = _ledger_folder(tmp_path)
    assert _readiness()[1] == "ok"

    # 백업을 복원한 DB — 파기 전 값·첨부가 돌아오고 워터마크·파기 기록은 없다.
    restored = StoredFile.objects.filter(pk=world.attachment.file_id)
    restored.update(status="ready", deleted_at=None)
    with with_tenant(world.hanbit):
        Student.objects.filter(pk=world.old.pk).update(name="김가람", phone=PHONE)
        StudentAttachment.objects.create(
            pk=world.attachment.pk, student=world.old, file=restored.get(), created_at=now()
        )
        Booking.objects.filter(student=world.old).update(memo="학부모 상담 필요")
    PurgedSubject.objects.all().delete()
    PurgeLog.objects.all().delete()
    PurgeWatermark.objects.all().delete()

    status, state = _readiness()
    assert (status, state) == (503, "purge_replay_pending")
    out, err = io.StringIO(), io.StringIO()
    with pytest.raises(CommandError):
        call_command("kit_check", stdout=out, stderr=err)
    assert "준비 privacy: purge_replay_pending" in err.getvalue()

    out = io.StringIO()
    call_command("kit_privacy", "reapply-purges", "--ledger", str(folder), stdout=out)
    assert "reapply 줄 1 다시 파기 1" in out.getvalue()
    with with_tenant(world.hanbit):
        assert _fresh(world.old).name == "탈퇴 회원"
        assert not StudentAttachment.objects.filter(student=world.old).exists()
        assert Booking.objects.get(student=world.old).memo == ""
    assert StoredFile.objects.get(pk=world.attachment.file_id).status == "deleted"
    assert PurgeLog.objects.get().replay is True
    assert _readiness()[1] == "ok"
    call_command("kit_check", stdout=io.StringIO(), stderr=io.StringIO())

    # 다시 돌려도 지울 것이 없다(이미 없는 행은 건너뛴다).
    out = io.StringIO()
    call_command("kit_privacy", "reapply-purges", "--ledger", str(folder), stdout=out)
    assert "다시 파기 0" in out.getvalue()


def test_marker_file_keeps_the_app_out_of_service(world: World, tmp_path: Path) -> None:
    from django.conf import settings
    from django.test import override_settings

    marker = tmp_path / "PURGE_REPLAY_PENDING"
    marker.write_text("restored")
    kit: Any = settings.SANDCORP_KIT
    conf = {**kit, "PRIVACY": {**kit["PRIVACY"], "PURGE_REPLAY_MARKER": str(marker)}}
    with override_settings(SANDCORP_KIT=conf):
        assert _readiness() == (503, "purge_replay_pending")
        call_command(
            "kit_privacy", "reapply-purges", "--ledger", str(tmp_path), stdout=io.StringIO()
        )
        assert not marker.exists()
        assert _readiness()[1] == "ok"


def test_unreadable_ledger_is_not_ready(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> str:
        raise OSError("ledger down")

    monkeypatch.setattr(ledger_fake.FakeLedger, "tail", lambda self: broken())
    assert _readiness() == (503, "purge_replay_ledger_unavailable")


def test_purge_command_runs_per_tenant(world: World) -> None:
    out = io.StringIO()
    with use_clock(FixedClock(TODAY)):
        call_command("kit_privacy", "purge", "--dry-run", "--tenant", "hanbit", stdout=out)
        assert f"hanbit: {NAME} 대상 1" in out.getvalue() and ledger_fake.LINES == []
        out = io.StringIO()
        call_command("kit_privacy", "purge", stdout=out)
    assert f"hanbit: {NAME} 파기 1" in out.getvalue() and f"dasom: {NAME} 파기 1" in out.getvalue()


# ── 리뷰 고침(영역 C) — 만료 파기 재적용·보관 표지 복원·파일 미완료·보관 중 접근 ─────────────────


def _recreate_payment(world: World) -> None:
    with with_tenant(world.hanbit):
        Payment.objects.create(
            pk=world.payment.pk,
            order_ref=world.payment.order_ref,
            amount=1000,
            gateway="fake",
            adapter="fake",
            account_id="fake",
            created_at=world.payment.created_at,
        )


def test_expired_payment_replay(world: World) -> None:
    """`release_holds` 의 줄(모델 = 결제, 정책 = 학생 정책)도 복원 뒤 다시 적용된다."""
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
        assert retention.release_holds(datetime(2034, 1, 2, tzinfo=UTC)) == 1
    released = ledger_fake.LINES[-1]
    assert (released.model, released.policy) == ("kit_payments.Payment", NAME)
    _recreate_payment(world)  # 백업 복원 — 만료된 결제가 되돌아온다
    with with_tenant(world.hanbit):
        assert retention.reapply_entry(released) is True
        assert not Payment.objects.filter(pk=world.payment.pk).exists()
        assert not HeldRecord.objects.exists()
        assert retention.reapply_entry(released) is False  # 멱등


def test_replay_preserves_legal_hold(world: World) -> None:
    """파기 전 백업을 복원하고 학생 파기를 다시 적용해도 결제 보관 표지가 되살아난다."""
    with with_tenant(world.hanbit):
        retention.run_policy(POLICY, TODAY)
        before = HeldRecord.objects.get()
        HeldRecord.objects.all().delete()  # 파기 전 백업에는 보관 표지가 없다
        retention.reapply_entry(ledger_fake.LINES[0])
        again = HeldRecord.objects.get()
        assert (again.model_label, again.object_id) == (before.model_label, before.object_id)
        assert (again.policy, again.basis, again.hold_until) == (
            before.policy,
            before.basis,
            before.hold_until,
        )
        assert retention.release_holds(datetime(2034, 1, 2, tzinfo=UTC)) == 1  # 만료 파기 가능


def test_file_failure_is_pending(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """파일 삭제가 실패하면 준비 상태가 정상이 아니고, 다음 실행이 파일을 다시 지운다."""
    from sandcorp_kit.storage import service as storage_service

    real = storage_service.discard_file

    def boom(stored: StoredFile) -> None:
        raise OSError("disk")

    monkeypatch.setattr(storage_service, "discard_file", boom)
    with with_tenant(world.hanbit), pytest.raises(OSError):
        retention.run_policy(POLICY, TODAY)
    assert retention.replay_state() == "files_pending"
    assert _readiness() == (503, "purge_replay_files_pending")
    assert StoredFile.objects.get(pk=world.attachment.file_id).status == "ready"

    monkeypatch.setattr(storage_service, "discard_file", real)
    with with_tenant(world.hanbit):
        assert retention.run_policy(POLICY, TODAY) == 0  # 학생은 이미 파기됐다
    assert StoredFile.objects.get(pk=world.attachment.file_id).status == "deleted"
    assert retention.replay_state() == "ok"


def test_retry_log_names_only_the_error_type(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """다시 지우기가 또 실패해도 로그에는 예외 종류 이름만 — 원문·traceback 은 없다."""
    from sandcorp_kit.storage import service as storage_service

    def boom(stored: StoredFile) -> None:
        raise RuntimeError("SYNTHETIC-SECRET-MARKER")

    monkeypatch.setattr(storage_service, "discard_file", boom)
    with with_tenant(world.hanbit), pytest.raises(RuntimeError):
        retention.run_policy(POLICY, TODAY)
    caplog.clear()
    with with_tenant(world.hanbit), caplog.at_level("WARNING"):
        assert retention.run_policy(POLICY, TODAY) == 0
    assert "files_pending" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "SYNTHETIC-SECRET-MARKER" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


def test_held_payment_requires_reveal(world: World) -> None:
    """보관 중인 결제는 일반 조회(`get_payment`)도 `privacy.reveal` 이 있어야 읽고 기록이 남는다."""
    from sandcorp_kit.payments import service as payments_service
    from sandcorp_kit.privacy.models import AccessLog

    reader = Principal(
        iss="kit",
        sub="u3",
        kind="user",
        via="web",
        user_id="3",
        tenant_id=world.hanbit.pk,
        scopes=frozenset({"payments.read"}),
    )
    revealer = Principal(
        iss="kit",
        sub="u4",
        kind="user",
        via="web",
        user_id="4",
        tenant_id=world.hanbit.pk,
        scopes=frozenset({"payments.read", "privacy.reveal"}),
    )
    with with_tenant(world.hanbit):
        assert payments_service.get_payment(reader, world.payment.pk).pk == world.payment.pk
        retention.run_policy(POLICY, TODAY)
        with pytest.raises(NotPermitted):
            payments_service.get_payment(reader, world.payment.pk)
        assert payments_service.get_payment(revealer, world.payment.pk).pk == world.payment.pk
        row = AccessLog.objects.get(target_type="kit_payments.Payment")
        assert row.detail == {"held": True} and row.target_id == world.payment.pk


def test_ledger_line_round_trips_holds_and_reads_old_lines() -> None:
    entry = ledger.Entry(
        id="01A",
        tenant="t",
        model="booking.Student",
        pk="1",
        policy="p",
        action="anonymize",
        purged_at="2030-06-01T03:00:00+00:00",
        holds=(
            ledger.Hold("kit_payments.Payment", "P1", "전자상거래법", "2034-12-31T00:00:00+00:00"),
        ),
    )
    assert ledger.Entry.loads(entry.dumps()) == entry
    old = (
        '{"id":"01A","tenant":"t","model":"m.M","pk":"1",'
        '"policy":"p","action":"delete","purged_at":"x"}'
    )
    assert ledger.Entry.loads(old).holds == ()
