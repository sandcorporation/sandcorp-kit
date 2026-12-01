"""데모 시나리오 — 데모 프런트가 쓰는 길.

`demo_seed` 뒤 브라우저처럼 CSRF 쿠키 → 로그인 → 메뉴 스코프.
"""

import pytest
from django.core.management import call_command
from django.test import Client

from sandcorp_kit.core.models import Membership

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


def _login(client: Client, username: str) -> int:
    client.get("/kit/auth/csrf/")
    token = client.cookies["csrftoken"].value
    response = client.post(
        "/kit/auth/login/",
        {"username": username, "password": "pw-for-test"},
        content_type="application/json",
        headers={"X-CSRFToken": token},
    )
    return response.status_code


def test_seed_then_browser_login_and_menu_scopes() -> None:
    call_command("demo_seed", password="pw-for-test")
    call_command("demo_seed", password="pw-for-test")  # 다시 돌려도 같다
    assert Membership.objects.filter(tenant__slug="hanbit").count() == 4

    browser = Client(enforce_csrf_checks=True)
    assert _login(browser, "viewer") == 200
    me = browser.get("/kit/perm/me/", headers=HANBIT)
    assert me.status_code == 200
    assert me.json()["scopes"] == ["booking.read"]

    owner = Client(enforce_csrf_checks=True)
    assert _login(owner, "owner") == 200
    assert "*" in owner.get("/kit/perm/me/", headers=HANBIT).json()["scopes"]


def test_login_without_csrf_is_refused() -> None:
    call_command("demo_seed", password="pw-for-test")
    browser = Client(enforce_csrf_checks=True)
    response = browser.post(
        "/kit/auth/login/",
        {"username": "viewer", "password": "pw-for-test"},
        content_type="application/json",
    )
    assert response.status_code == 403
