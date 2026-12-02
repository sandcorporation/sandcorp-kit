"""`AUTH["REFRESH_REUSE_GRACE"]` — 회전 직후 재전송 유예(#155). 벡터가 못 보는 곳만 본다."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.core.checks import run_checks

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.models import RefreshToken, RefreshTokenFamily
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from tests.oauth import auth_settings, https, issue, oauth_client, refresh, sign_in
from tests.people import member

pytestmark = pytest.mark.django_db


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def owner(clock: FixedClock) -> Membership:
    install_test_keys()
    oauth_client()
    return member(Tenant.objects.create(slug="hanbit", name="한빛 수학학원"), "owner", "owner")


@pytest.mark.parametrize("bad", [-1, 301, 1.5, "30", True, None])
def test_system_check_flags_a_bad_grace(bad: object) -> None:
    with auth_settings(REFRESH_REUSE_GRACE=bad):
        assert "kit_auth.E006" in {m.id for m in run_checks()}


@pytest.mark.parametrize("good", [0, 30, 300])
def test_system_check_accepts_a_grace(good: int) -> None:
    with auth_settings(REFRESH_REUSE_GRACE=good):
        assert "kit_auth.E006" not in {m.id for m in run_checks()}


def test_replay_inside_grace_leaves_one_successor_and_no_alarm(
    owner: Membership, clock: FixedClock
) -> None:
    with auth_settings(REFRESH_REUSE_GRACE=30):
        first = issue(sign_in(owner.user_id))
        rotated = refresh(https(), first["refresh_token"]).json()
        clock.advance(5)
        again = refresh(https(), first["refresh_token"]).json()
        assert again["refresh_token"] == rotated["refresh_token"]
        assert again["access_token"] != rotated["access_token"]
        assert RefreshToken.objects.count() == 2  # 처음 토큰 + 후속 하나
        assert not AuditEvent.objects.filter(action="auth.token.reuse_detected").exists()
        # 후속 토큰은 정상으로 이어 쓴다
        assert refresh(https(), rotated["refresh_token"]).status_code == 200


def test_replay_after_the_successor_was_used_is_reuse(owner: Membership, clock: FixedClock) -> None:
    with auth_settings(REFRESH_REUSE_GRACE=30):
        first = issue(sign_in(owner.user_id))
        rotated = refresh(https(), first["refresh_token"]).json()
        assert refresh(https(), rotated["refresh_token"]).status_code == 200
        clock.advance(5)
        assert refresh(https(), first["refresh_token"]).status_code == 400
        assert RefreshTokenFamily.objects.get().revoke_reason == "reuse"
        assert AuditEvent.objects.filter(action="auth.token.reuse_detected").count() == 1


def test_without_grace_tokens_stay_random(owner: Membership) -> None:
    """설정이 없으면 후속 토큰은 옛 토큰에서 정해지지 않는다(지금 동작)."""
    from sandcorp_kit.auth import issuer

    first = issue(sign_in(owner.user_id))
    rotated = refresh(https(), first["refresh_token"]).json()
    assert rotated["refresh_token"] != issuer.successor_of(first["refresh_token"])
