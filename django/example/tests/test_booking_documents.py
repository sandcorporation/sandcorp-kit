"""데모 시나리오 — 수강료 견적서와 월 정산서 PDF 발행.

견적서는 예약에서, 정산서는 마감한 정산 기간에서 **서버가** 데이터를 만든다(클라이언트는 금액을 못
보낸다). 렌더러는 가짜 자식(받은 HTML 을 PDF 흉내 바이트에 담아 돌려준다)이라 외부 의존 없이 돈다.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from booking.models import Booking, Course, Student
from booking.payments import booking_ref
from django.test import Client

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.documents import render
from sandcorp_kit.documents.models import Document
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.payments import fake, jobs
from sandcorp_kit.storage import service as storage
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

PAID_AT = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
CLOSE_AT = datetime(2026, 4, 2, 0, 0, tzinfo=UTC)
HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
FEE = 150000
_ECHO = importlib.util.find_spec("tests.documents_echo_child")
assert _ECHO is not None and _ECHO.origin is not None
ECHO_COMMAND = [sys.executable, "-I", _ECHO.origin]  # 가짜 렌더러 자식


@dataclass
class World:
    hanbit: Tenant
    dasom: Tenant
    staff: Membership
    owner: Membership
    booking: Booking
    free: Booking
    foreign: Booking


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·렌더러·가짜 PG 는 시험마다 건다."""
    with use_clock(FixedClock(PAID_AT)), render.use_command(ECHO_COMMAND):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        dasom = Tenant.objects.create(slug="dasom", name="다솜")
        staff = member(hanbit, "teacher", "staff")
        owner = member(hanbit, "owner", "admin")
        member(dasom, "other", "admin")
        with with_tenant(hanbit):
            kim = Student.objects.create(name="김하나", phone="01000000001")
            math = Course.objects.create(name="수학 종합반", fee=FEE)
            free = Course.objects.create(name="무료 체험반", fee=0)
            booking = Booking.objects.create(course=math, student=kim)
            free_booking = Booking.objects.create(course=free, student=kim)
        with with_tenant(dasom):
            lee = Student.objects.create(name="이둘", phone="01000000002")
            art = Course.objects.create(name="미술반", fee=90000)
            foreign = Booking.objects.create(course=art, student=lee)
        return World(hanbit, dasom, staff, owner, booking, free_booking, foreign)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    fake.PG.reset()
    with use_clock(FixedClock(PAID_AT)), render.use_command(ECHO_COMMAND):
        yield world
    fake.PG.reset()


world = shared_fixture(_build_world, _enter_world, name="world")


def pay(world: World) -> str:
    teacher = login(world.staff)
    made = teacher.post(
        "/kit/payments/prepare",
        {"order_ref": booking_ref(world.booking.pk), "gateway": "toss"},
        content_type="application/json",
        headers=HANBIT,
    )
    assert made.status_code == 201, made.content
    pid = str(made.json()["payment"]["id"])
    done = teacher.post(
        f"/kit/payments/payments/{pid}/complete",
        {"paymentKey": "pk-1", "orderId": pid, "amount": str(FEE)},
        content_type="application/json",
        headers=HANBIT,
    )
    assert done.status_code == 200, done.content
    worker.run_once("w1")
    return pid


def close_month(world: World) -> str:
    with use_clock(FixedClock(CLOSE_AT)), with_tenant(world.hanbit):
        jobs.close_month(JobContext("payments.settlement.close", world.hanbit, CLOSE_AT, 1))
    owner = login(world.owner)
    (period,) = owner.get("/kit/payments/settlements", headers=HANBIT).json()["periods"]
    assert period["status"] == "closed"
    return str(period["id"])


def post(client: Client, path: str, headers: dict[str, str] = HANBIT) -> Response:
    return client.post(path, data={}, content_type="application/json", headers=headers)


def pdf_text(doc_id: str, tenant: Tenant) -> str:
    with with_tenant(tenant):
        doc = Document.objects.get(pk=doc_id)
        assert doc.file is not None
        return storage.read_bytes(doc.file).decode("utf-8", "replace")


def test_quote_is_built_from_the_booking_and_issued_once(world: World) -> None:
    teacher = login(world.staff)
    with use_clock(FixedClock(CLOSE_AT)), render.use_command(ECHO_COMMAND):
        first = teacher.post(
            f"/api/bookings/{world.booking.pk}/quote",
            data={"unit_price": 1},  # 보낸 금액은 무시된다
            content_type="application/json",
            headers=HANBIT,
        )
        again = post(teacher, f"/api/bookings/{world.booking.pk}/quote")
    assert first.status_code == 201, first.content
    body = first.json()
    assert (body["type"], body["status"], body["number"]) == ("quote", "issued", "Q-2026-0001")
    assert body["ref"] == booking_ref(world.booking.pk) and body["pages"] == 1
    assert again.status_code == 201 and again.json()["id"] == body["id"]
    text = pdf_text(body["id"], world.hanbit)
    assert "김하나" in text and "수학 종합반" in text and "150,000원" in text
    with with_tenant(world.hanbit):
        assert Document.objects.count() == 1


def test_quote_refusals(world: World) -> None:
    teacher = login(world.staff)
    with use_clock(FixedClock(CLOSE_AT)), render.use_command(ECHO_COMMAND):
        assert post(teacher, f"/api/bookings/{world.free.pk}/quote").status_code == 409
        assert post(teacher, "/api/bookings/999999/quote").status_code == 404
        # 다른 학원의 예약은 없는 것과 같다
        assert post(teacher, f"/api/bookings/{world.foreign.pk}/quote").status_code == 404
        assert post(Client(), f"/api/bookings/{world.booking.pk}/quote").status_code == 401
        viewer = login(member(world.hanbit, "reader", "viewer"))
        assert post(viewer, f"/api/bookings/{world.booking.pk}/quote").status_code == 403
        get = teacher.get(f"/api/bookings/{world.booking.pk}/quote", headers=HANBIT)
        assert get.status_code == 405
    with with_tenant(world.hanbit):
        assert Document.objects.count() == 0


def test_settlement_document_only_for_a_closed_period(world: World) -> None:
    pay(world)
    owner = login(world.owner)
    with use_clock(FixedClock(CLOSE_AT)):
        with with_tenant(world.hanbit):
            from sandcorp_kit.payments import settlement

            start, end = settlement.month_window(2026, 3)
            period = settlement.open_period("2026-03", start, end)
        early = post(owner, f"/api/settlements/{period.pk}/document")
        assert early.status_code == 409
        assert early.json()["status"] == "open"
        assert (
            post(owner, "/api/settlements/00000000000000000000000000/document").status_code == 404
        )


def test_settlement_document_from_the_closed_month(world: World) -> None:
    pay(world)
    period_id = close_month(world)
    owner = login(world.owner)
    with use_clock(FixedClock(CLOSE_AT)), render.use_command(ECHO_COMMAND):
        made = post(owner, f"/api/settlements/{period_id}/document")
        again = post(owner, f"/api/settlements/{period_id}/document")
        # 정산을 읽을 권한이 없는 직원, 로그인 없음, 다른 학원 관리자
        assert post(login(world.staff), f"/api/settlements/{period_id}/document").status_code == 403
        assert post(Client(), f"/api/settlements/{period_id}/document").status_code == 401
        other = login(Membership.objects.get(user__username="other"))
        assert post(other, f"/api/settlements/{period_id}/document", DASOM).status_code == 404
    assert made.status_code == 201, made.content
    body = made.json()
    assert (body["type"], body["number"], body["status"]) == ("settlement", "S-2026-0001", "issued")
    assert again.json()["id"] == body["id"]
    text = pdf_text(body["id"], world.hanbit)
    assert "2026-03" in text and "150,000원" in text
    with with_tenant(world.hanbit):
        (doc,) = Document.objects.all()
        (line,) = doc.data["lines"]
        assert (line["gross"], line["refunded"], line["payout"]) == (FEE, 0, FEE - line["fee"])


def test_documents_are_tenant_scoped_and_hide_the_snapshot(world: World) -> None:
    teacher = login(world.staff)
    with use_clock(FixedClock(CLOSE_AT)), render.use_command(ECHO_COMMAND):
        made = post(teacher, f"/api/bookings/{world.booking.pk}/quote").json()
    listed = teacher.get("/kit/documents/documents", headers=HANBIT).json()
    assert [d["id"] for d in listed["documents"]] == [made["id"]]
    assert "김하나" not in str(listed) and "data" not in listed["documents"][0]
    other = login(Membership.objects.get(user__username="other"))
    assert other.get("/kit/documents/documents", headers=DASOM).json()["documents"] == []
    assert other.get(f"/kit/documents/documents/{made['id']}", headers=DASOM).status_code == 404


def test_render_failure_keeps_the_number_and_hides_the_data(world: World) -> None:
    teacher = login(world.staff)
    failing = ["python3", "-I", "-c", "import sys; sys.exit(3)"]
    with use_clock(FixedClock(CLOSE_AT)), render.use_command(failing):
        failed = post(teacher, f"/api/bookings/{world.booking.pk}/quote")
    assert failed.status_code == 500
    assert failed.json()["error"] == "render_failed"
    assert "김하나" not in failed.content.decode()
    with with_tenant(world.hanbit):
        (draft,) = Document.objects.all()
        assert (draft.status, draft.number) == ("draft", "Q-2026-0001")
    # 렌더러가 살아나면 같은 요청이 같은 번호의 문서를 끝낸다
    with use_clock(FixedClock(CLOSE_AT)), render.use_command(ECHO_COMMAND):
        done = post(teacher, f"/api/bookings/{world.booking.pk}/quote")
    assert done.status_code == 201
    assert (done.json()["id"], done.json()["number"], done.json()["status"]) == (
        draft.pk,
        "Q-2026-0001",
        "issued",
    )
