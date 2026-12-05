"""같은 테넌트·같은 `external_ref` 의 동시 가져오기는 한 행(규약: inquiry.md 「앱 이전 길」).
경합은 PostgreSQL·MySQL 에서만 약속한다."""

from __future__ import annotations

import dataclasses
import threading
import time
from collections import Counter
from datetime import UTC, datetime

import pytest
from django.db import connection

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.inquiry import imports, service
from sandcorp_kit.inquiry.imports import AUDIT_IMPORTED, ImportedInquiry, import_record
from sandcorp_kit.inquiry.models import SCOPE_IMPORT, Inquiry
from sandcorp_kit.privacy.models import AccessLog
from tests.inquiry.test_inquiry_race import _lock_waiters
from tests.inquiry_helpers import BODY, EMAIL, NAME, Sites, principal

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor == "sqlite", reason="경합 시험은 PostgreSQL·MySQL"),
]

RECORD = ImportedInquiry(
    external_ref="900",
    name=NAME,
    email=EMAIL,
    body=BODY,
    kind="general",
    received_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
)
RUNNERS = 6


def prime(sites: Sites) -> None:
    """사슬 머리(감사·접속기록)를 먼저 만든다 — 머리가 없을 때 동시 첫 기록은 MySQL 교착."""
    who = principal(sites.hanbit, SCOPE_IMPORT, sub="mover")
    with with_tenant(sites.hanbit):
        import_record(who, dataclasses.replace(RECORD, external_ref="first"))


def stored(sites: Sites, ref: str) -> tuple[int, int, int]:
    with with_tenant(sites.hanbit):
        return (
            Inquiry.objects.filter(external_ref=ref).count(),
            AuditEvent.objects.filter(action=AUDIT_IMPORTED, target_id__in=_ids(ref)).count(),
            AccessLog.objects.filter(action="import", target_id__in=_ids(ref)).count(),
        )


def _ids(ref: str) -> list[str]:
    return list(Inquiry.objects.filter(external_ref=ref).values_list("pk", flat=True))


def test_many_connections_importing_the_same_ref_make_one_row(sites: Sites) -> None:
    prime(sites)
    who = principal(sites.hanbit, SCOPE_IMPORT, sub="mover")
    created: list[bool] = []
    errors: list[BaseException] = []
    guard = threading.Lock()
    start = threading.Barrier(RUNNERS)

    def attempt() -> None:
        try:
            start.wait()
            with with_tenant(sites.hanbit):
                got = import_record(who, RECORD)
            with guard:
                created.append(got.created)
        except BaseException as error:  # 시험이 모은다
            with guard:
                errors.append(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt) for _ in range(RUNNERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert errors == []
    assert Counter(created) == Counter(
        {True: 1, False: RUNNERS - 1}
    )  # 한 번만 만들고 나머지는 건너뜀
    assert stored(sites, RECORD.external_ref) == (1, 1, 1)


def test_forced_overlap_the_second_waits_for_the_first_commit_then_skips(
    sites: Sites, monkeypatch: pytest.MonkeyPatch
) -> None:
    """첫 연결이 저장하고 커밋하기 전에 멈춘 사이 둘째가 같은 행의 잠금을 기다리게 한다 — 기다림이
    시작된 뒤에야 첫 연결이 커밋한다(고정 대기 없이 잠금 대기를 본다)."""
    prime(sites)
    who = principal(sites.hanbit, SCOPE_IMPORT, sub="mover")
    held = threading.Event()
    waited: list[bool] = []
    real_audit = service._audit

    def audited(action: str, inquiry: Inquiry) -> None:
        real_audit(action, inquiry)
        if inquiry.external_ref == RECORD.external_ref:
            held.set()  # 행을 썼고 아직 커밋 전이다
            deadline = time.monotonic() + 8
            while _lock_waiters() == 0 and time.monotonic() < deadline:
                threading.Event().wait(0.01)
            waited.append(_lock_waiters() > 0)

    monkeypatch.setattr(imports, "_audit", audited)
    verdicts: dict[str, object] = {}

    def run(name: str) -> None:
        try:
            with with_tenant(sites.hanbit):
                verdicts[name] = import_record(who, RECORD).created
        except KitError as error:
            verdicts[name] = error.code
        finally:
            connection.close()

    one = threading.Thread(target=run, args=("one",))
    one.start()
    assert held.wait(8)
    two = threading.Thread(target=run, args=("two",))
    two.start()
    one.join(timeout=12)
    two.join(timeout=12)
    assert waited == [True]  # 둘째가 정말 잠금을 기다렸다
    assert verdicts == {"one": True, "two": False}
    assert stored(sites, RECORD.external_ref) == (1, 1, 1)
