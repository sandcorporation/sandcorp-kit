"""데모 시나리오 — 수강 계약서 서명 요청 → 코드 확인·동의 → 서명 → 완료본 교부 → `verify`.

계약서 데이터는 서버가 예약에서 만든다. 수강생은 로그인이 없고 메일로 받은 링크와 코드만 쓴다.
메일은 시험 메일함(locmem), 렌더러는 가짜 자식이라 외부 계정·의존 없이 돈다.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from booking.models import Booking, Course, Student
from django.core import mail
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.documents import render, signing
from sandcorp_kit.documents.models import Document, SignRequest
from tests.people import login, member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
HANBIT = {"X-Tenant": "hanbit"}
DASOM = {"X-Tenant": "dasom"}
EMAIL = "hana@example.com"
BASE = "/kit/documents"
_ECHO = importlib.util.find_spec("tests.documents_echo_child")
assert _ECHO is not None and _ECHO.origin is not None
ECHO_COMMAND = [sys.executable, "-I", _ECHO.origin]
LINK = re.compile(r"/sign/([A-Za-z0-9_.-]+)/page")
DONE = re.compile(r"/completed/([A-Za-z0-9_.-]+)")
CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
PNG_B64 = (  # 1x1 PNG
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@dataclass
class World:
    hanbit: Tenant
    dasom: Tenant
    staff: Membership
    owner: Membership
    booking: Booking
    nocontact: Booking
    foreign: Booking


def _build_world() -> World:
    """DB 행을 모듈에서 한 번 만든다(`shared_rows.py`) — 시계·렌더러 명령은 시험마다 건다."""
    with use_clock(FixedClock(NOW)), render.use_command(ECHO_COMMAND):
        hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
        dasom = Tenant.objects.create(slug="dasom", name="다솜")
        staff = member(hanbit, "teacher", "staff")
        owner = member(hanbit, "owner", "admin")
        member(dasom, "other", "admin")
        with with_tenant(hanbit):
            kim = Student.objects.create(name="김하나", phone="01000000001", email=EMAIL)
            lone = Student.objects.create(name="이연락", phone="")
            math = Course.objects.create(name="수학 종합반", fee=150000)
            booking = Booking.objects.create(course=math, student=kim)
            nocontact = Booking.objects.create(course=math, student=lone)
        with with_tenant(dasom):
            lee = Student.objects.create(name="이둘", phone="01000000002", email="d@example.com")
            art = Course.objects.create(name="미술반", fee=90000)
            foreign = Booking.objects.create(course=art, student=lee)
        return World(hanbit, dasom, staff, owner, booking, nocontact, foreign)


@contextmanager
def _enter_world(world: World) -> Iterator[World]:
    with use_clock(FixedClock(NOW)), render.use_command(ECHO_COMMAND):
        yield world


world = shared_fixture(_build_world, _enter_world, name="world")


def post(client: Client, path: str, data: object = None, **headers: str) -> Response:
    return client.post(path, data=data or {}, content_type="application/json", headers=headers)


def contract(client: Client, booking: Booking, headers: dict[str, str] = HANBIT) -> Response:
    return client.post(
        f"/api/bookings/{booking.pk}/contract",
        data={"amount": 1},  # 보낸 금액은 무시된다
        content_type="application/json",
        headers=headers,
    )


def mails() -> list[str]:
    worker.run_once("w1")
    return [str(m.body) for m in mail.outbox if EMAIL in m.to]


def test_contract_is_signed_by_the_student_and_verified(world: World, tmp_path: Path) -> None:
    owner = login(world.owner)
    with use_clock(FixedClock(NOW)), render.use_command(ECHO_COMMAND):
        made = contract(owner, world.booking)
        assert made.status_code == 201, made.content
        body = made.json()
        doc, req = body["document"], body["sign_request"]
        assert (doc["type"], doc["status"], doc["number"]) == ("contract", "issued", "C-2026-0001")
        assert req["status"] == "sent" and req["contact_kind"] == "email"
        assert EMAIL not in str(body) and "token" not in str(body)  # 링크는 수강생에게만 간다

        link = LINK.search(mails()[-1])
        assert link is not None
        token = link.group(1)
        student = Client()  # 로그인 없음 — 링크가 입장권
        base = f"{BASE}/sign/{token}"
        assert student.get(base).json()["number"] == "C-2026-0001"
        assert post(student, f"{base}/code").status_code == 200
        code = CODE.search(mails()[-1])
        assert code is not None
        verified = post(student, f"{base}/verify", {"code": code.group(1)})
        assert verified.status_code == 200, verified.content
        access = {"X-Sign-Access": verified.json()["access"]}
        pdf = student.get(f"{base}/document", headers=access)
        assert (
            pdf.status_code == 200
            and b"150,000" in pdf.content
            and "김하나".encode() in pdf.content
        )
        signed = post(
            student,
            f"{base}/sign",
            {
                "method": "draw",
                "image": PNG_B64,
                "consent": True,
                "consent_version": signing.CONSENT_VERSION,
            },
            **access,
        )
        assert signed.status_code == 200 and signed.json()["completed"] is True
        done = DONE.search(mails()[-1])
        assert done is not None  # 완료본 교부 메일
        final = student.get(f"{BASE}/completed/{done.group(1)}")
        assert final.status_code == 200 and final["Content-Type"] == "application/pdf"

    with with_tenant(world.hanbit):
        assert Document.objects.get(pk=doc["id"]).status == Document.Status.SIGNED
        assert SignRequest.objects.get(pk=req["id"]).status == SignRequest.Status.SIGNED
    path = tmp_path / "completed.pdf"
    path.write_bytes(final.content)
    call_command("kit_documents", "verify", str(path), "--tenant", "hanbit")

    again = contract(owner, world.booking)  # 서명을 마친 계약서는 다시 요청하지 않는다
    assert again.status_code == 409


def test_contract_resend_invalidates_the_previous_link(world: World) -> None:
    owner = login(world.owner)
    with use_clock(FixedClock(NOW)), render.use_command(ECHO_COMMAND):
        first = contract(owner, world.booking).json()["sign_request"]
        second = contract(owner, world.booking).json()
    assert second["document"]["id"] == first["document"]  # 계약서는 한 장
    assert second["sign_request"]["id"] != first["id"]
    with with_tenant(world.hanbit):
        assert SignRequest.objects.get(pk=first["id"]).status == SignRequest.Status.EXPIRED
        assert Document.objects.count() == 1


def test_contract_denials_and_tenant_isolation(world: World) -> None:
    with use_clock(FixedClock(NOW)), render.use_command(ECHO_COMMAND):
        assert contract(Client(), world.booking).status_code == 401
        assert contract(login(world.staff), world.booking).status_code == 403  # 서명 요청 권한 없음
        owner = login(world.owner)
        assert contract(owner, world.foreign).status_code == 404  # 다른 학원의 예약
        assert contract(owner, world.nocontact).status_code == 409  # 연락처 없음
        assert (
            contract(login(member(world.dasom, "x", "admin")), world.booking, DASOM).status_code
            == 404
        )
    with with_tenant(world.hanbit):
        assert Document.objects.count() == 0 and SignRequest.objects.count() == 0
    with with_tenant(world.dasom):
        assert Document.objects.count() == 0
