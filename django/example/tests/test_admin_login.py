"""데모 시나리오 — 원장이 관리자 웹에 로그인해 예약을 고치고, 비밀번호를 잊어 메일로 재설정한다.

브라우저처럼 CSRF 를 검사하는 클라이언트로 돈다.
재설정 메일은 데모 설정에선 콘솔, 시험에선 메모리 우편함.
"""

import pytest
from booking.models import Booking, Course, Student
from django.core import mail
from django.test import Client

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from tests.people import member

pytestmark = pytest.mark.django_db

PASSWORD = "director-pass-1234"


def _browser() -> tuple[Client, dict[str, str]]:
    client = Client(enforce_csrf_checks=True)
    assert client.get("/kit/auth/csrf/").status_code == 204
    token = client.cookies["csrftoken"].value
    return client, {"X-CSRFToken": token, "X-Tenant": "hanbit"}


def _post(client: Client, url: str, body: object, headers: dict[str, str]) -> int:
    return client.post(url, body, content_type="application/json", headers=headers).status_code


def test_director_logs_in_edits_and_logs_out() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    director.user.set_password(PASSWORD)
    director.user.save()
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반"),
            student=Student.objects.create(name="가상 학생", phone="010-0000-0001"),
        )
    browser, headers = _browser()
    url = f"/api/bookings/{booking.pk}"

    assert browser.get(url, headers=headers).status_code == 401
    assert _post(browser, "/kit/auth/login/", {"username": "director", "password": "x"}, {}) == 403
    login = {"username": "director", "password": PASSWORD}
    assert _post(browser, "/kit/auth/login/", login, headers) == 200

    # 로그인 뒤 CSRF 토큰이 바뀐다 — 새 쿠키로 쓰기 요청.
    headers["X-CSRFToken"] = browser.cookies["csrftoken"].value
    edit = {"memo": "창가 자리"}
    no_csrf = {"X-Tenant": "hanbit"}
    assert (
        browser.patch(url, edit, content_type="application/json", headers=no_csrf).status_code
        == 403
    )
    assert (
        browser.patch(url, edit, content_type="application/json", headers=headers).status_code
        == 200
    )

    assert browser.get("/kit/auth/logout/").status_code == 405
    assert _post(browser, "/kit/auth/logout/", {}, headers) == 204
    assert browser.get(url, headers=headers).status_code == 401


def test_forgotten_password_reset_by_mail() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    director = member(hanbit, "director", "admin")
    director.user.email = "director@academy.test"
    director.user.set_password(PASSWORD)
    director.user.save()
    old_session, _ = _browser()
    old_session.force_login(director.user)

    browser, headers = _browser()
    assert (
        _post(browser, "/kit/auth/password/reset/", {"email": "director@academy.test"}, headers)
        == 202
    )
    (message,) = mail.outbox
    assert message.to == ["director@academy.test"]
    link = next(line for line in message.body.splitlines() if "?token=" in line)
    assert link.startswith("https://admin.academy.test/password/reset?token=")

    body = {"token": link.split("?token=")[1], "password": "new-director-pass"}
    assert _post(browser, "/kit/auth/password/reset/confirm/", body, headers) == 204
    assert old_session.get("/kit/auth/session/").status_code == 401
    login = {"username": "director", "password": "new-director-pass"}
    assert _post(browser, "/kit/auth/login/", login, headers) == 200
