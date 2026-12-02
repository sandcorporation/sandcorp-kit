"""데모 시나리오 — 원장이 아이디 칸에 비밀번호를 잘못 붙여 넣어도 감사에 원문이 남지 않는다.

학원 두 곳이 같은 서버를 쓴다. 감사 행은 요청한 학원의 것이고, 해시 사슬도 이어진다.
"""

from typing import Any

import pytest
from django.test import Client, override_settings

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.models import Tenant
from tests.people import member

pytestmark = pytest.mark.django_db

PASSWORD = "director-pass-1234"
PASTED = "Director-Pass-Pasted-1234"


def _browser(tenant: str) -> tuple[Client, dict[str, str]]:
    client = Client(enforce_csrf_checks=True)
    assert client.get("/kit/auth/csrf/").status_code == 204
    return client, {"X-CSRFToken": client.cookies["csrftoken"].value, "X-Tenant": tenant}


def _login(tenant: str, username: str, password: str) -> int:
    browser, headers = _browser(tenant)
    body = {"username": username, "password": password}
    return browser.post(
        "/kit/auth/login/", body, content_type="application/json", headers=headers
    ).status_code


def _kit(settings: Any, mode: str) -> Any:  # Any: pytest-django settings 픽스처·override 문맥
    kit = {**settings.SANDCORP_KIT}
    return override_settings(
        SANDCORP_KIT={**kit, "AUTH": {**kit["AUTH"], "LOGIN_ID_IN_AUDIT": mode}}
    )


@pytest.mark.parametrize("mode", ["hash", "omit"])
def test_pasted_password_leaves_no_trace_in_either_academy(settings: Any, mode: str) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    other = Tenant.objects.create(slug="other", name="다른 학원")
    director = member(hanbit, "director", "admin")
    director.user.set_password(PASSWORD)
    director.user.save()

    with _kit(settings, mode):
        assert _login("hanbit", PASTED, PASSWORD) == 401
        assert _login("other", PASTED, PASSWORD) == 401
        assert _login("hanbit", "director", PASSWORD) == 200

    failed = list(AuditEvent.objects.filter(action="auth.login.failed"))
    assert {r.tenant_id for r in failed} == {hanbit.pk, other.pk}  # 학원별로 따로 쌓인다
    for row in AuditEvent.objects.all():
        assert PASTED.lower() not in repr(row.meta).lower() + str(row.target_id).lower()
    assert all(("username_hash" in r.meta) is (mode == "hash") for r in failed)
    assert all("username" not in r.meta for r in failed)
    if mode == "hash":  # 학원이 달라도 같은 값(키는 서버 비밀 하나)
        assert len({r.meta["username_hash"] for r in failed}) == 1
    assert all(broken is None for _, _, broken in chain.verify())
