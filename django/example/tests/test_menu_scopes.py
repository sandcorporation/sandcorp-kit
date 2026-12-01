"""데모 시나리오 — 관리 화면 메뉴. 화면은 `GET /kit/perm/me/` 가 내준 스코프로만 메뉴를 고른다.

열람자에게는 예약 열람만, 원장에게는 역할 관리까지 보인다. 메뉴를 숨겨도 각 길은 다시 검사한다.
"""

import pytest
from django.test import Client

from sandcorp_kit.core.models import Tenant
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


def test_menu_scopes_follow_roles() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    viewer = login(member(hanbit, "viewer", "viewer"))
    owner = login(member(hanbit, "owner", "owner"))

    seen = viewer.get("/kit/perm/me/", headers=HANBIT).json()
    assert seen == {"tenant": str(hanbit.pk), "scopes": ["booking.read"]}
    # 메뉴에서 숨긴 길을 직접 불러도 서버가 막는다.
    assert viewer.get("/kit/perm/roles/", headers=HANBIT).status_code == 403

    scopes = owner.get("/kit/perm/me/", headers=HANBIT).json()["scopes"]
    assert "role.read" in scopes or "*" in scopes


def test_menu_scopes_need_login() -> None:
    Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    response = Client().get("/kit/perm/me/", headers=HANBIT)
    assert response.status_code == 401
    assert Client().post("/kit/perm/me/", headers=HANBIT).status_code in (401, 403, 405)
