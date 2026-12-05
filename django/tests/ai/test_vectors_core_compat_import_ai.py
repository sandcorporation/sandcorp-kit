"""ImportJob·AiRun 호환 벡터(`spec/vectors/core/compat/transitions/`) — M0.2 ②.

전이표로 옮기기 전에 찍은 지금 동작이다. 옮긴 뒤에도 같아야 한다(임대·정산 의미는 바꾸지 않는다).
확정의 끝 쓰기·되돌림·실패 쓰기와 줄 저장은 주인 조건 아래 한 트랜잭션이다(E3 #82) — 늦은 확정은
줄 저장까지 롤백하고 아무 상태도 쓰지 않는다.
"""

from __future__ import annotations

import dataclasses
import io
import threading
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest
from booking.models import Student
from booking.sheets import STUDENT_SHEET
from django.conf import settings
from django.db import IntegrityError, connection
from django.db.models.signals import post_init
from django.test import override_settings
from openpyxl import Workbook

from sandcorp_kit.ai import budget
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.ai.providers import Usage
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
from sandcorp_kit.usage import reservation as usage_reservation
from sandcorp_kit.usage import service as usage_service
from sandcorp_kit.usage.models import UsageCounter
from sandcorp_kit.usage.values import Amounts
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
    """줄 저장 기록 — 스레드 이름별 건수. `raises` 면 저장 대신 오류, `conflict` 면 유일 제약
    오류. `pause` 는 "first" 스레드를 저장 직전(`pause_after` 면 직후)에 멈춘다. `before` 는 저장
    직전에 부른다."""

    def __init__(self) -> None:
        self.saved: dict[str, int] = {}
        self.raises = False
        self.conflict = False
        self.pause: tuple[threading.Event, threading.Event] | None = None
        self.pause_after = False
        self.before: Callable[[], object] | None = None

    def save(self, principal: Principal, values: Mapping[str, object], existing: object) -> None:
        if self.before is not None:
            self.before()
        if self.raises:
            raise RuntimeError("저장 실패")
        if self.conflict:
            raise IntegrityError("유일 제약")
        who = threading.current_thread().name
        if not self.pause_after:
            self._wait(who)
        Student.objects.create(name=str(values["name"]), phone=str(values["phone"]))
        self.saved[who] = self.saved.get(who, 0) + 1
        if self.pause_after:
            self._wait(who)

    def _wait(self, who: str) -> None:
        if self.pause is not None and who == "first":
            started, go = self.pause
            started.set()
            assert go.wait(5)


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
    job = _job(case["status"], locked_ms=case.get("locked_ms"), created_at=old)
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


@pytest.mark.parametrize("case", _params(IMPORT["late_commit"]))
def test_import_late_commit(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, rows: _Rows, signals: list[str]
) -> None:
    """확정이 줄 저장 중에 임대를 넘기면 끝 쓰기·되돌림·실패 쓰기가 0행 → 줄 저장까지
    롤백(E3 #82)."""
    job = importing.upload(WHO, _spec(rows), "s.xlsx", _xlsx())
    rows.before = lambda: clock.advance(case["advance_ms"] / 1000)
    rows.raises = case["fault"] == "raises"
    rows.conflict = case["fault"] == "conflict"
    error = _commit(job.pk, rows)
    job.refresh_from_db()
    got = {
        "error": error,
        "status": job.status,
        "students": Student.objects.filter(phone=PHONE).count(),
        "signals": len(signals),
        "locked_ms": _ms(job.locked_until),
    }
    assert got == case["expect"]
    if error is not None:  # 늦은 확정은 수·오류도 쓰지 않는다 — 다음 주인이 다시 잰다
        assert (job.total, job.valid, job.invalid, job.error, job.committed_hash) == (
            1,
            1,
            0,
            "",
            None,
        )


def test_import_purge_does_not_expire_job_claimed_meanwhile(
    tenant: Tenant, clock: FixedClock
) -> None:
    """`purge_expired` 가 읽은 뒤 확정이 잡은 행은 만료로 덮지 않는다(E3 #82 입구 — `expire`
    조건)."""
    old = START - importing.retention() - timedelta(seconds=1)
    job = _job("validated", created_at=old)

    def claimed_meanwhile(sender: type, instance: ImportJob, **kwargs: object) -> None:
        if instance.pk == job.pk and instance.status == "validated":
            ImportJob.objects.filter(pk=job.pk).update(  # check_tenancy: allow — 시험 준비
                status="committing", locked_until=START + importing.COMMIT_LEASE
            )

    post_init.connect(claimed_meanwhile, sender=ImportJob, dispatch_uid="purge-race")
    try:
        purged = importing.purge_expired()
    finally:
        post_init.disconnect(dispatch_uid="purge-race")
    job.refresh_from_db()
    got = {"purged": purged, "status": job.status, "content_cleared": bytes(job.content) == b""}
    assert got == IMPORT["purge_race"]["expect"]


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
    """E3(#82) — 늦은 첫 확정은 두 번째 확정의 committed 를 되돌리지 않는다."""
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


@pytest.fixture
def race_tenant(transactional_db: None) -> Iterator[Tenant]:
    if connection.vendor == "sqlite":
        pytest.skip("SQLite 는 행 잠금이 없다 — PostgreSQL·MySQL 칸에서 돈다")
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        yield tenant


def test_import_e3_reclaimed_after_rows(
    race_tenant: Tenant, clock: FixedClock, rows: _Rows, signals: list[str]
) -> None:
    """E3(#82) — 줄을 저장한 늦은 확정과 다시 잡은 확정이 겹쳐도 줄은 한 번만 저장된다."""
    job = importing.upload(WHO, _spec(rows), "s.xlsx", _xlsx())
    started, go = threading.Event(), threading.Event()
    rows.pause = (started, go)
    rows.pause_after = True
    results: dict[str, str | None] = {}
    errors: list[BaseException] = []

    def first() -> None:
        try:
            with with_tenant(race_tenant):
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
        importing._claim(job.pk)  # 다른 확정이 다시 잡는다
    finally:
        go.set()
        thread.join(10)
    assert not errors, errors
    job.refresh_from_db()
    expect = IMPORT["e3_reclaimed_after_rows"]["expect"]
    after_first = {
        "first": "committed" if results["first"] is None else results["first"],
        "students_after_first": Student.objects.filter(phone=PHONE).count(),
        "status_after_first": job.status,
    }
    # 다시 잡은 확정이 멈췄다가(임대 만료) 다음 확정이 끝까지 간다.
    clock.advance((importing.COMMIT_LEASE + timedelta(seconds=1)).total_seconds())
    rows.pause = None
    threading.current_thread().name = "second"
    try:
        second = _commit(job.pk, rows)
    finally:
        threading.current_thread().name = "MainThread"
    job.refresh_from_db()
    got = after_first | {
        "second": "committed" if second is None else second,
        "status": job.status,
        "signals": len(signals),
        "students": Student.objects.filter(phone=PHONE).count(),
    }
    assert got == expect
    assert signals == ["second"]


# --- AiRun ---

AI = {"ROUTES": {"t": ["fake:main"]}}
RULE = "ai.monthly.cost"
MONTH = "2026-03"


@pytest.fixture
def ai_limit() -> Iterator[None]:
    usage = {
        **cast(dict[str, Any], settings.SANDCORP_KIT["USAGE"]),
        "PRICES": {"fake:main": {"input": 1, "output": 1}},
        "RULES": [{"key": RULE, "limit": int(AIRUN["monthly_limit_micro_usd"])}],
    }
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AI": AI, "USAGE": usage}):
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
        month=MONTH,
        principal="1",
        principal_kind="user",
        **fields,
    )


def _amounts(usd: str) -> Amounts:
    return Amounts(requests=1, tokens=0, cost_usd=Decimal(usd))


def _counter(**fields: int) -> UsageCounter:
    return UsageCounter.objects.get_or_create(
        rule_key=RULE, scope_key="-", window_key=MONTH, defaults=fields
    )[0]


def _micro(value: int) -> str:
    return str(value)


@pytest.mark.parametrize("case", _params(AIRUN["reserve"]))
def test_airun_reserve(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, ai_limit: None, completed: list[str]
) -> None:
    _counter(used=int(case["used"]), reserved=int(case["reserved"]))
    run = _run()
    reservation = budget.reserve(WHO, run, _amounts(case["amount_usd"]))
    stored = AiRun.objects.get(pk=run.pk)
    got = {
        "status": stored.status,
        "settled": stored.settled_at is not None,
        "reservation": reservation is not None and stored.usage_reservation_id == reservation.id,
        "counter_reserved": _micro(_counter().reserved),
        "error_code": stored.error_code,
        "signals": len(completed),
    }
    assert got == case["expect"]


@pytest.mark.parametrize("case", _params(AIRUN["settle"]))
def test_airun_settle(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, ai_limit: None, completed: list[str]
) -> None:
    # 정산이 끝난 행(이미 정산·한도 거부)의 예약은 앞서 닫혔다 — 예약 없이 부른다
    reservation = (
        None
        if case["settled"]
        else usage_service.reserve(
            WHO, call_type="ai.t", model="fake:main", amounts=_amounts("0.000010")
        )
    )
    run = _run(
        status=case["status"],
        usage_reservation_id=None if reservation is None else reservation.id,
        settled_at=START if case["settled"] else None,
    )
    run.save(force_insert=True)
    result = budget.settle(
        run, Decimal("0.000003"), case["to"], reservation=reservation, usage=Usage(input=3)
    )
    run.refresh_from_db()
    counter = UsageCounter.objects.filter(rule_key=RULE).first()
    got = {
        "result": result,
        "status": run.status,
        "signals": len(completed),
        "counter_used": _micro(0 if counter is None else counter.used),
        "counter_reserved": _micro(0 if counter is None else counter.reserved),
    }
    assert got == case["expect"]


@pytest.mark.parametrize("case", _params(AIRUN["expire"]))
def test_airun_expire(
    case: dict[str, Any], tenant: Tenant, clock: FixedClock, ai_limit: None, completed: list[str]
) -> None:
    """시한(`usage.expire`)이 예약액으로 확정하면 구독이 열린 `AiRun` 을 `error` 로 닫는다."""
    assert AIRUN["reservation_ttl_ms"] == usage_reservation.DEFAULT_TTL / timedelta(milliseconds=1)
    reservation = usage_service.reserve(
        WHO, call_type="ai.t", model="fake:main", amounts=_amounts("0.000010")
    )
    run = _run(
        status=case["status"],
        usage_reservation_id=reservation.id,
        settled_at=START if case["settled"] else None,
    )
    run.save(force_insert=True)
    clock.advance(case["age_ms"] / 1000)
    usage_service.expire()
    run.refresh_from_db()
    counter = _counter()
    got = {
        "status": run.status,
        "settled": run.settled_at is not None,
        "cost_usd": str(run.cost_usd),
        "signals": len(completed),
        "counter_used": _micro(counter.used),
        "counter_reserved": _micro(counter.reserved),
    }
    assert got == case["expect"]
