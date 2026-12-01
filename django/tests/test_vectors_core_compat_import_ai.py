"""ImportJob·AiRun 호환 벡터(`spec/vectors/core/compat/transitions/`) — M0.2 ②.

전이표로 옮기기 전에 찍은 지금 동작이다. 옮긴 뒤에도 같아야 한다(임대·정산 의미는 바꾸지 않는다).
E3(#82) 회귀 사례는 지금 동작을 고정할 뿐이다 — #82 에서 바뀐다.
"""

from __future__ import annotations

import dataclasses
import io
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from booking.models import Student
from booking.sheets import STUDENT_SHEET
from django.conf import settings
from django.db import connection
from django.test import override_settings
from openpyxl import Workbook

from sandcorp_kit.ai import budget
from sandcorp_kit.ai.models import AiBudget, AiRun
from sandcorp_kit.ai.signals import run_completed
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.sheets import importing
from sandcorp_kit.sheets.models import ImportJob
from sandcorp_kit.sheets.signals import import_committed
from sandcorp_kit.sheets.spec import SheetSpec
from tests.vectors import load

IMPORT = load("core/compat/transitions/importjob.json")
AIRUN = load("core/compat/transitions/airun.json")
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
WHO = Principal(
    iss="kit", sub="u1", kind="user", via="web", user_id="1", scopes=frozenset({"sheets.import"})
)
PHONE = "010-0000-0021"


def _params(items: list[dict[str, Any]]) -> list[Any]:  # Any: pytest.param
    return [pytest.param(item, id=item["name"]) for item in items]


def _at(ms: int | None) -> datetime | None:
    return None if ms is None else START + timedelta(milliseconds=ms)


def _ms(value: datetime | None) -> int | None:
    return None if value is None else round((value - START) / timedelta(milliseconds=1))


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


@pytest.fixture
def tenant(db: None) -> Iterator[Tenant]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


# --- ImportJob ---


class _Rows:
    """줄 저장 기록 — 스레드 이름별 건수. `raises` 면 저장 대신 오류."""

    def __init__(self) -> None:
        self.saved: dict[str, int] = {}
        self.raises = False
        self.pause: tuple[threading.Event, threading.Event] | None = None

    def save(self, principal: Principal, values: Mapping[str, object], existing: object) -> None:
        if self.raises:
            raise RuntimeError("저장 실패")
        who = threading.current_thread().name
        if self.pause is not None and who == "first":
            started, go = self.pause
            started.set()
            assert go.wait(5)
        Student.objects.create(name=str(values["name"]), phone=str(values["phone"]))
        self.saved[who] = self.saved.get(who, 0) + 1


@pytest.fixture
def rows() -> _Rows:
    return _Rows()


@pytest.fixture
def signals() -> Iterator[list[str]]:
    sent: list[str] = []

    def receive(**kwargs: object) -> None:
        sent.append(threading.current_thread().name)

    import_committed.connect(receive, dispatch_uid="compat-import")
    yield sent
    import_committed.disconnect(dispatch_uid="compat-import")


def _spec(rows: _Rows) -> SheetSpec:
    return dataclasses.replace(STUDENT_SHEET, mode="create", save_row=rows.save, write_scope="")


def _xlsx(phone: str = PHONE) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["이름", "연락처", "이메일", "수업"])
    sheet.append(["가상 학생 21", phone, None, None])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _job(status: str, *, locked_ms: int | None = None, **fields: object) -> ImportJob:
    fields.setdefault("file_hash", f"hash-{status}-{locked_ms}")
    return ImportJob.objects.create(
        spec_key="students",
        content=b"x",
        created_by="1",
        status=status,
        locked_until=_at(locked_ms),
        **fields,
    )


@pytest.mark.parametrize("case", _params(IMPORT["claim"]))
def test_import_claim(case: dict[str, Any], tenant: Tenant, clock: FixedClock) -> None:
    job = _job(case["status"], locked_ms=case["locked_ms"])
    got: dict[str, object]
    try:
        importing._claim(job.pk)
        got = {"claimed": True}
    except importing.ImportState as error:
        got = {"claimed": False, "error": error.code}
    job.refresh_from_db()
    got |= {"status": job.status, "locked_ms": _ms(job.locked_until)}
    assert got == case["expect"]
    assert IMPORT["commit_lease_ms"] == _ms(START + importing.COMMIT_LEASE)


@pytest.mark.parametrize("case", _params(IMPORT["purge"]))
def test_import_purge(case: dict[str, Any], tenant: Tenant, clock: FixedClock) -> None:
    old = START - importing.retention() - timedelta(seconds=1)
    job = _job(case["status"], created_at=old)
    fresh = _job("validated", created_at=START)
    expect = case["expect"]
    assert importing.purge_expired() == (1 if expect["content_cleared"] else 0)
    job.refresh_from_db()
    fresh.refresh_from_db()
    got = {"status": job.status, "content_cleared": bytes(job.content) == b""}
    assert got == expect
    assert (job.purged_at is not None) == expect["content_cleared"]
    assert (fresh.status, bytes(fresh.content)) == ("validated", b"x")


def _commit(job_id: str, rows: _Rows) -> str | None:
    try:
        importing.commit(WHO, _spec(rows), job_id)
    except KitError as error:
        return error.code
    except RuntimeError:
        return "RuntimeError"
    return None


@pytest.mark.parametrize("case", _params(IMPORT["commit"]))
def test_import_commit(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, rows: _Rows, signals: list[str]
) -> None:
    job = importing.upload(WHO, _spec(rows), "s.xlsx", _xlsx())
    assert job.status == "validated"
    before = case["before"]
    if before == "same_key_created":
        Student.objects.create(name="먼저 온 학생", phone=PHONE)
    elif before == "save_raises":
        rows.raises = True
    elif before == "same_file_committed":
        _job("committed", file_hash=job.file_hash, committed_hash=job.file_hash)
    error = _commit(job.pk, rows)
    job.refresh_from_db()
    got = {
        "error": error,
        "status": job.status,
        "committed": job.committed_hash is not None,
        "signals": len(signals),
        "rows": sum(rows.saved.values()),
        "locked": job.locked_until is not None,
        "counts": [job.total, job.valid, job.invalid],
    }
    assert got == case["expect"]


def test_import_revalidation_failure_can_commit_again(
    tenant: Tenant, clock: FixedClock, rows: _Rows, signals: list[str]
) -> None:
    job = importing.upload(WHO, _spec(rows), "s.xlsx", _xlsx())
    Student.objects.create(name="먼저 온 학생", phone=PHONE)
    assert _commit(job.pk, rows) == "revalidation_failed"
    Student.objects.filter(phone=PHONE).delete()
    assert _commit(job.pk, rows) is None
    job.refresh_from_db()
    assert (job.status, len(signals), sum(rows.saved.values())) == ("committed", 1, 1)


@pytest.fixture
def live_tenant(transactional_db: None) -> Iterator[Tenant]:
    # 명세 Y08: PostgreSQL. MySQL 은 첫 확정의 FOR UPDATE 갭 잠금이 두 번째 확정의 줄 저장을 막는다.
    if connection.vendor != "postgresql":
        pytest.skip("E3 회귀는 PostgreSQL 칸에서 돈다")
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


def test_import_e3_late_first_commit(
    live_tenant: Tenant, clock: FixedClock, rows: _Rows, signals: list[str]
) -> None:
    """E3(#82) — 지금 동작 고정. 늦은 첫 확정이 두 번째 확정의 결과를 validated 로 되돌린다."""
    job = importing.upload(WHO, _spec(rows), "s.xlsx", _xlsx())
    started, go = threading.Event(), threading.Event()
    rows.pause = (started, go)
    results: dict[str, str | None] = {}
    errors: list[BaseException] = []

    def first() -> None:
        try:
            with with_tenant(live_tenant):
                results["first"] = _commit(job.pk, rows)
        except BaseException as error:  # 스레드 오류를 본 스레드로 넘긴다
            errors.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=first, name="first")
    thread.start()
    try:
        assert started.wait(5)
        clock.advance((importing.COMMIT_LEASE + timedelta(seconds=1)).total_seconds())
        threading.current_thread().name = "second"
        results["second"] = _commit(job.pk, rows)
    finally:
        threading.current_thread().name = "MainThread"
        go.set()
        thread.join(10)
    assert not errors, errors
    job.refresh_from_db()
    expect = IMPORT["e3_late_first_commit"]["expect"]
    got = {
        "first": "committed" if results["first"] is None else results["first"],
        "second": "committed" if results["second"] is None else results["second"],
        "rows": rows.saved,
        "status": job.status,
        "committed": job.committed_hash is not None,
        "signals": len(signals),
        "students": Student.objects.filter(phone=PHONE).count(),
    }
    assert got == expect
    assert signals == ["second"]


# --- AiRun ---

AI = {"ROUTES": {"t": ["fake:main"]}, "PRICES": {"fake:main": {"input": 1, "output": 1}}}


@pytest.fixture
def ai_limit() -> Iterator[None]:
    limit = AIRUN["monthly_limit_krw"]
    kit = {**settings.SANDCORP_KIT, "AI": {**AI, "KRW_PER_USD": 1400, "MONTHLY_LIMIT_KRW": limit}}
    with override_settings(SANDCORP_KIT=kit):
        yield


@pytest.fixture
def completed() -> Iterator[list[str]]:
    sent: list[str] = []

    def receive(run: AiRun, **kwargs: object) -> None:
        sent.append(run.status)

    run_completed.connect(receive, dispatch_uid="compat-airun")
    yield sent
    run_completed.disconnect(dispatch_uid="compat-airun")


def _run(**fields: object) -> AiRun:
    return AiRun(
        purpose="t",
        provider="fake",
        model="main",
        input_digest="d",
        month="2026-03",
        principal="1",
        principal_kind="user",
        **fields,
    )


@pytest.mark.parametrize("case", _params(AIRUN["reserve"]))
def test_airun_reserve(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, ai_limit: None, completed: list[str]
) -> None:
    AiBudget.objects.create(
        month="2026-03", spent=Decimal(case["spent"]), reserved=Decimal(case["reserved"])
    )
    run = budget.reserve(_run(), Decimal(case["amount"]))
    stored = AiRun.objects.get(pk=run.pk)
    got = {
        "status": stored.status,
        "settled": stored.settled_at is not None,
        "reserved_krw": format(stored.reserved_krw.normalize(), "f"),
        "budget_reserved": format(AiBudget.objects.get(month="2026-03").reserved.normalize(), "f"),
        "signals": len(completed),
    }
    assert got == case["expect"]


@pytest.mark.parametrize("case", _params(AIRUN["settle"]))
def test_airun_settle(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, ai_limit: None, completed: list[str]
) -> None:
    AiBudget.objects.create(month="2026-03", reserved=Decimal(10))
    run = _run(
        status=case["status"],
        reserved_krw=Decimal(10),
        settled_at=START if case["settled"] else None,
    )
    run.save(force_insert=True)
    result = budget.settle(run, Decimal(3), case["to"])
    run.refresh_from_db()
    got = {"result": result, "status": run.status, "signals": len(completed)}
    assert got == case["expect"]
    spent = AiBudget.objects.get(month="2026-03").spent
    assert spent == (Decimal(3) if result else Decimal(0))


@pytest.mark.parametrize("case", _params(AIRUN["stale"]))
def test_airun_settle_stale(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, ai_limit: None
) -> None:
    assert AIRUN["stale_after_ms"] == budget.STALE_AFTER / timedelta(milliseconds=1)
    run = _run(
        status=case["status"],
        created_at=START - timedelta(milliseconds=case["age_ms"]),
        settled_at=START if case["settled"] else None,
    )
    run.save(force_insert=True)
    budget.settle_stale()
    run.refresh_from_db()
    assert {"status": run.status, "settled": run.settled_at is not None} == case["expect"]
