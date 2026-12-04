"""데모 시나리오 — 학원 중도 환불(일할 계산 정책)과 월 정산 마감.

3월 10일(한국 12시)에 수강료 150,000원을 결제하고, 3월 11일부터 나오지 않는 수강생에게
정책으로 환불을 계산해 돌려준 뒤, 4월 2일 월 정산을 닫는다.
정산 줄은 매출·환불·수수료(3%)를 모은 한 줄이다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest
from booking.models import Booking, Course, Student
from booking.payments import booking_ref
from django.test import Client
from policies import academy_fee, mid_term_refund

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.payments import fake, jobs, service
from sandcorp_kit.payments.models import Payment, Refund, SettlementLine
from sandcorp_kit.payments.settlement import FEE_RULES, LineDraft
from tests.people import login, member
from tests.shared_rows import shared_fixture

pytestmark = pytest.mark.django_db

PAID_AT = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
CLOSE_AT = datetime(2026, 4, 2, 0, 0, tzinfo=UTC)
HANBIT = {"X-Tenant": "hanbit"}
TERM = (date(2026, 3, 1), date(2026, 3, 31))
FEE = 150000


@dataclass
class World:
    hanbit: Tenant
    staff: Membership
    owner: Membership
    booking: Booking


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·가짜 PG 는 시험마다 건다."""
    with use_clock(FixedClock(PAID_AT)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        staff = member(hanbit, "teacher", "staff")
        owner = member(hanbit, "owner", "admin")
        with with_tenant(hanbit):
            kim = Student.objects.create(name="김하나", phone="01000000001")
            course = Course.objects.create(name="수학 종합반", fee=FEE)
            booking = Booking.objects.create(course=course, student=kim)
        return World(hanbit, staff, owner, booking)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    fake.PG.reset()
    with use_clock(FixedClock(PAID_AT)):
        yield world
    fake.PG.reset()


world = shared_fixture(_build_world, _enter_world, name="world")


def admin_of(tenant: Tenant) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub="owner",
        kind="user",
        via="web",
        user_id="owner",
        tenant_id=tenant.pk,
        scopes=frozenset({"payments.pay", "payments.refund", "payments.read"}),
    )


def post(client: Client, path: str, data: object) -> dict[str, object]:
    response = client.post(path, data=data, content_type="application/json", headers=HANBIT)
    assert response.status_code == 200, response.content
    body: dict[str, object] = response.json()
    return body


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
    done = post(
        teacher,
        f"/kit/payments/payments/{pid}/complete",
        {"paymentKey": "pk-1", "orderId": pid, "amount": str(FEE)},
    )
    assert done["status"] == "paid"
    worker.run_once("w1")
    return pid


def test_mid_term_policy_rounds_used_up_to_ten_won() -> None:
    # 31일 중 10일 사용: 150,000 × 10 / 31 = 48,387.09… → 10원 단위 올림 48,390
    left = mid_term_refund(FEE, *TERM, leaves_on=date(2026, 3, 11))
    assert (left.used, left.refundable) == (48390, 101610)
    assert mid_term_refund(FEE, *TERM, leaves_on=date(2026, 3, 1)).refundable == FEE  # 시작 전
    assert mid_term_refund(FEE, *TERM, leaves_on=date(2026, 4, 1)).refundable == 0  # 다 씀


def test_academy_fee_rule_is_registered_and_floors_to_won() -> None:
    assert FEE_RULES.get("default") is academy_fee
    assert academy_fee(LineDraft("2026-03", "default", 1, 150000, 101610)) == 1451
    assert academy_fee(LineDraft("2026-03", "default", 1, 1000, 5000)) == 0


def test_refund_by_policy_then_month_close(world: World) -> None:
    pid = pay(world)
    left = mid_term_refund(FEE, *TERM, leaves_on=date(2026, 3, 11))
    with use_clock(FixedClock(PAID_AT)), with_tenant(world.hanbit):
        refund = service.request_refund(
            admin_of(world.hanbit),
            pid,
            amount=left.refundable,
            reason="중도 퇴원",
            idempotency_key="leave-1",
        )
    assert (refund.status, refund.amount) == ("completed", 101610)
    with with_tenant(world.hanbit):
        # 가짜 PG 재조회가 결제 시각을 덮으므로 결제 시각은 결제 때로 되돌려 둔다
        Payment.objects.filter(pk=pid).update(paid_at=PAID_AT)
        assert Refund.objects.get().completed_at is not None

    with use_clock(FixedClock(CLOSE_AT)), with_tenant(world.hanbit):
        report = jobs.close_month(
            JobContext("payments.settlement.close", world.hanbit, CLOSE_AT, 1)
        )
    assert report == {"opened": 1, "closed": 1, "resumed": 0}

    owner = login(world.owner)
    listed = owner.get("/kit/payments/settlements", headers=HANBIT).json()["periods"]
    assert [(p["key"], p["status"]) for p in listed] == [("2026-03", "closed")]
    detail = owner.get(f"/kit/payments/settlements/{listed[0]['id']}", headers=HANBIT).json()
    (line,) = detail["lines"]
    assert (line["gross"], line["refunded"], line["fee"], line["payout"]) == (
        FEE,
        101610,
        1451,
        FEE - 101610 - 1451,
    )
    with with_tenant(world.hanbit):
        assert SettlementLine.objects.count() == 1

    # 정산 권한이 없는 직원은 정산을 못 본다
    denied = login(world.staff).get("/kit/payments/settlements", headers=HANBIT)
    assert denied.status_code == 403
