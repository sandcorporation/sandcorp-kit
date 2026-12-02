"""데모 시나리오 — 앱이 리프레시 응답을 놓치고 같은 토큰으로 재시도한다(`REFRESH_REUSE_GRACE`).

유예 안의 재시도는 같은 후속 리프레시 토큰과 새 액세스 토큰을 받아 계속 쓴다. 유예가 지난 재시도는
재사용이라 그 로그인이 끊긴다(후속 토큰도 죽는다).
"""

from datetime import UTC, datetime

import pytest

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.oauth import auth_settings, https, issue, oauth_client, refresh, sign_in
from tests.people import member

pytestmark = pytest.mark.django_db

BOOKINGS = "/api/bookings"


def _api(token: str) -> int:
    http = https(Authorization=f"Bearer {token}", **{"X-Tenant": "hanbit"})
    return http.get(BOOKINGS).status_code


def test_retry_inside_grace_continues_and_after_grace_ends_the_login() -> None:
    install_test_keys()
    oauth_client()
    director = member(
        Tenant.objects.create(slug="hanbit", name="한빛 수학학원"), "director", "owner"
    )
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with auth_settings(REFRESH_REUSE_GRACE=30), use_clock(clock):
        first = issue(sign_in(director.user_id))
        lost = refresh(https(), first["refresh_token"]).json()  # 응답이 앱에 닿지 못했다
        clock.advance(10)
        retry = refresh(https(), first["refresh_token"]).json()
        assert retry["refresh_token"] == lost["refresh_token"]
        assert _api(retry["access_token"]) == 200
        assert refresh(https(), retry["refresh_token"]).status_code == 200

    with auth_settings(REFRESH_REUSE_GRACE=30), use_clock(clock):
        second = issue(sign_in(director.user_id), verifier="w" * 43)
        sent = refresh(https(), second["refresh_token"]).json()
        clock.advance(31)
        assert refresh(https(), second["refresh_token"]).status_code == 400
        assert refresh(https(), sent["refresh_token"]).status_code == 400
