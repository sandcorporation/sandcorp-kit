"""데모 시나리오 — 예약 수강료 결제 → 예약 확정, 사람 승인 환불(spec/modules/payments.md 「데모」).

직원이 학생 대신 신청 예약(`booking:<id>`)의 결제를 시작하면 금액은 서버가 수업 수강료에서 다시
계산한다. 승인되면 `payments.payment.paid` 구독자가 예약을 확정한다(확정 메일 포함). 환불은 MCP
도구가 제안만 만들고 다른 직원이 웹 세션에서 승인해야 PG 취소가 나간다. 모두 fake 어댑터로 돈다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from booking.models import Booking, Course, Student
from booking.notify import install_templates
from booking.payments import booking_ref, confirm_paid
from django.test import Client

from sandcorp_kit.auth.session import AUTH_AT
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.notify.models import Message
from sandcorp_kit.payments import fake
from sandcorp_kit.payments.models import Payment, Refund
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

NOON = datetime(2026, 3, 10, 3, 0, tzinfo=UTC)
HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
MCP = "https://api.academy.test/mcp"
PG = fake.PG


@dataclass
class World:
    hanbit: Tenant
    dasom: Tenant
    staff: Membership
    alice: Membership
    bob: Membership
    booking: Booking
    free: Booking


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·가짜 PG 는 시험마다 건다."""
    with use_clock(FixedClock(NOON)):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        dasom = Tenant.objects.create(slug="dasom", name="다솜")
        staff = member(hanbit, "teacher", "staff")
        alice = member(hanbit, "alice", "admin")
        bob = member(hanbit, "bob", "admin")
        member(dasom, "dasom-admin", "admin")
        with with_tenant(hanbit):
            install_templates()
            kim = Student.objects.create(name="김하나", phone="01000000001", email="kim@x.test")
            paid_course = Course.objects.create(name="수학 기초", fee=15000)
            free_course = Course.objects.create(name="무료 체험")
            booking = Booking.objects.create(course=paid_course, student=kim)
            free = Booking.objects.create(course=free_course, student=kim)
        return World(hanbit, dasom, staff, alice, bob, booking, free)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    PG.reset()
    with use_clock(FixedClock(NOON)):
        yield world
    PG.reset()


world = shared_fixture(_build_world, _enter_world, name="world")


def fresh(m: Membership) -> Client:
    client = login(m)
    session = client.session
    session[AUTH_AT] = NOON.timestamp()
    session.save()
    return client


def call(client: Client, path: str, data: object, headers: dict[str, str]) -> Response:
    return client.post(path, data=data, content_type="application/json", headers=headers)


def start(client: Client, booking: Booking, headers: dict[str, str] = HANBIT) -> Response:
    return call(
        client,
        "/kit/payments/prepare",
        {"order_ref": booking_ref(booking.pk), "gateway": "toss", "amount": 1},
        headers,
    )


def pay(world: World) -> str:
    """결제를 시작하고 PG 승인까지 끝낸다. 결제 id."""
    teacher = login(world.staff)
    made = start(teacher, world.booking)
    assert made.status_code == 201, made.content
    payment = made.json()["payment"]
    done = call(
        teacher,
        f"/kit/payments/payments/{payment['id']}/complete",
        {"paymentKey": "pk-1", "orderId": payment["id"], "amount": "15000"},
        HANBIT,
    )
    assert done.status_code == 200, done.content
    assert done.json()["status"] == "paid"
    worker.run_once("w1")  # 결제 사건 배달 — 구독자가 예약을 확정한다
    return str(payment["id"])


def status_of(world: World, booking: Booking) -> str:
    with with_tenant(world.hanbit):
        return str(Booking.objects.get(pk=booking.pk).status)


def test_payment_amount_comes_from_course_fee_and_confirms_booking(world: World) -> None:
    teacher = login(world.staff)
    made = start(teacher, world.booking)  # 본문의 amount 1 은 무시된다
    assert made.status_code == 201, made.content
    body = made.json()
    assert (body["payment"]["amount"], body["checkout"]["amount"]) == (15000, 15000)
    assert (body["payment"]["order_ref"], body["payment"]["status"]) == (
        f"booking:{world.booking.pk}",
        "ready",
    )
    assert status_of(world, world.booking) == "requested"  # 승인 전에는 확정하지 않는다

    pay_id = body["payment"]["id"]
    done = call(
        teacher,
        f"/kit/payments/payments/{pay_id}/complete",
        {"paymentKey": "pk-1", "orderId": pay_id, "amount": "15000"},
        HANBIT,
    )
    assert (done.status_code, done.json()["status"]) == (200, "paid")
    worker.run_once("w1")
    assert status_of(world, world.booking) == "confirmed"
    with with_tenant(world.hanbit):
        assert Message.objects.filter(recipient="kim@x.test").count() == 1  # 확정 메일 한 통
    worker.run_once("w1")  # 한 번 더 돌아도 그대로
    assert status_of(world, world.booking) == "confirmed"
    with with_tenant(world.hanbit):
        assert Message.objects.filter(recipient="kim@x.test").count() == 1


def test_tampered_amount_does_not_confirm(world: World) -> None:
    teacher = login(world.staff)
    pay_id = start(teacher, world.booking).json()["payment"]["id"]
    refused = call(
        teacher,
        f"/kit/payments/payments/{pay_id}/complete",
        {"paymentKey": "pk-1", "orderId": pay_id, "amount": "100"},
        HANBIT,
    )
    assert refused.status_code >= 400
    worker.run_once("w1")
    assert status_of(world, world.booking) == "requested"
    with with_tenant(world.hanbit):
        assert Payment.objects.get().status != "paid"


def test_entrance_refusals(world: World) -> None:
    teacher = login(world.staff)
    assert start(Client(), world.booking).status_code == 401  # 로그인 없음
    viewer = login(member(world.hanbit, "viewer", "viewer"))
    assert start(viewer, world.booking).status_code == 403  # `payments.pay` 없음
    assert start(teacher, world.free).status_code == 409  # 수강료 없는 수업
    other = login(member(world.dasom, "dasom-staff", "staff"))
    assert start(other, world.booking, DASOM).status_code == 404  # 다른 학원의 예약
    assert start(teacher, world.booking, {"X-Tenant": "nowhere"}).status_code >= 400
    pay(world)
    assert start(teacher, world.booking).status_code == 409  # 이미 확정된 예약
    with with_tenant(world.hanbit):
        assert Payment.objects.count() == 1


def test_other_academy_cannot_read_payment(world: World) -> None:
    pay_id = pay(world)
    other = login(member(world.dasom, "dasom-staff", "staff"))
    assert other.get(f"/kit/payments/payments/{pay_id}", headers=DASOM).status_code == 404
    assert (
        login(world.staff).get(f"/kit/payments/payments/{pay_id}", headers=HANBIT).status_code
        == 200
    )


def test_paid_event_twice_and_expired_booking(world: World) -> None:
    ref = booking_ref(world.booking.pk)
    with with_tenant(world.hanbit):
        Booking.objects.filter(pk=world.booking.pk).update(status="expired")
        assert confirm_paid(ref) is True  # 승인 뒤에 만료됐어도 돈이 들어왔으니 확정
        assert confirm_paid(ref) is False  # 다시 배달돼도 한 번
        assert confirm_paid("booking:abc") is False
        assert confirm_paid("order:1") is False
        Booking.objects.filter(pk=world.booking.pk).update(status="cancelled")
        assert confirm_paid(ref) is False  # 취소된 예약은 두고 사람이 판단한다


def test_refund_is_proposed_by_mcp_and_executed_after_other_staff_approves(world: World) -> None:
    pay_id = pay(world)
    install_test_keys()
    app = oauth_client("claude", scopes=("payments.refund",))
    token = kit_token(world.alice.user, app, world.hanbit, scope="payments.refund", resource=MCP)
    claude = Client(headers=HANBIT)
    ask = rpc(
        "tools/call",
        {
            "name": "refund_payment",
            "arguments": {"payment": pay_id, "amount": 5000, "reason": "일부 환불"},
        },
    )
    with use_clock(FixedClock(NOON)):
        result = post(claude, ask, token=token).json()["result"]["structuredContent"]
        assert result["status"] == "pending_approval"
        pid = result["proposal_id"]
        assert PG.cancel_effects == 0  # 승인 전에는 PG 취소가 나가지 않는다
        with with_tenant(world.hanbit):
            assert not Refund.objects.exists()

        def approve(m: Membership) -> dict[str, object]:
            response = fresh(m).post(
                f"/kit/ai/proposals/{pid}/approve",
                {},
                content_type="application/json",
                headers=HANBIT,
            )
            data: dict[str, object] = response.json()
            data["_status"] = response.status_code
            return data

        assert approve(world.alice)["error"] == "self_approval"
        assert PG.cancel_effects == 0
        done = approve(world.bob)
        again = approve(world.bob)
    assert (done["status"], done["_status"]) == ("executed", 200)
    assert again["error"] == "proposal_conflict"
    assert PG.cancel_effects == 1
    with with_tenant(world.hanbit):
        payment = Payment.objects.get()
        refund = Refund.objects.get()
    assert (payment.status, payment.cancelled_amount) == ("partial_cancelled", 5000)
    assert (refund.status, refund.amount, refund.idempotency_key) == ("completed", 5000, pid)


def test_refund_tool_hidden_and_refused_without_scope(world: World) -> None:
    pay_id = pay(world)
    install_test_keys()
    app = oauth_client("claude", scopes=("booking.read",))
    token = kit_token(world.alice.user, app, world.hanbit, scope="booking.read", resource=MCP)
    claude = Client(headers=HANBIT)
    with use_clock(FixedClock(NOON)):
        listed = post(claude, rpc("tools/list"), token=token).json()["result"]["tools"]
        assert "refund_payment" not in [t["name"] for t in listed]
        ask = rpc(
            "tools/call", {"name": "refund_payment", "arguments": {"payment": pay_id, "amount": 1}}
        )
        assert post(claude, ask, token=token).status_code == 403
    assert PG.cancel_effects == 0
