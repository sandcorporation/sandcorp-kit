"""리프레시 흐름을 HTTP 입구에서 — 백엔드를 `KIT_STATE_BACKEND` 로 바꿔도 같은 결과(#168).

db 는 `test_auth_server`·`test_auth_refresh_grace` 가 이미 본다. 여기는 db 가 아닌 백엔드로
같은 흐름(회전·재사용·유예·회수·비밀번호 변경·grant 회수)을 돌린다.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import User
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import issuer
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.signals import revoke_refresh_families
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core import state
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from tests.oauth import auth_settings, https, issue, oauth_client, post_form, refresh, sign_in
from tests.people import member

pytestmark = pytest.mark.django_db

BACKENDS = ["memory", "redis"]


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest) -> Iterator[str]:
    name = str(request.param)
    url = os.environ.get("KIT_TEST_REDIS_URL", "")
    if name == "redis" and not url:
        pytest.skip("KIT_TEST_REDIS_URL 이 없다")
    state.reset()
    prefix = f"t{uuid.uuid4().hex[:8]}"
    with override_settings(
        KIT_STATE_BACKEND=name, KIT_STATE_REDIS_URL=url, KIT_STATE_REDIS_PREFIX=prefix
    ):
        yield name
        flush = getattr(state.refresh_store(), "flush", None)
        if flush is not None:
            flush()
    state.reset()


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def owner(backend: str, clock: FixedClock) -> Membership:
    install_test_keys()
    oauth_client()
    return member(Tenant.objects.create(slug="hanbit", name="한빛 수학학원"), "owner", "owner")


def test_rotation_then_reuse_revokes_the_family_and_alarms_once(owner: Membership) -> None:
    first = issue(sign_in(owner.user_id))
    rotated = refresh(https(), first["refresh_token"])
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert second["scope"] == "booking.read"
    reuse = refresh(https(), first["refresh_token"])
    assert (reuse.status_code, reuse.json()["error"]) == (400, "invalid_grant")
    assert refresh(https(), second["refresh_token"]).status_code == 400
    assert AuditEvent.objects.filter(action="auth.token.reuse_detected").count() == 1


def test_refresh_expires(owner: Membership, clock: FixedClock) -> None:
    tokens = issue(sign_in(owner.user_id))
    clock.advance(issuer.REFRESH_TTL + 1)
    assert refresh(https(), tokens["refresh_token"]).status_code == 400


def test_resource_mismatch_is_invalid_target_and_does_not_consume_the_token(
    owner: Membership,
) -> None:
    tokens = issue(sign_in(owner.user_id))
    wrong = refresh(https(), tokens["refresh_token"], resource="https://api.academy.test/mcp")
    assert (wrong.status_code, wrong.json()["error"]) == (400, "invalid_target")
    assert refresh(https(), tokens["refresh_token"]).status_code == 200


def test_grace_replay_returns_the_same_successor(owner: Membership, clock: FixedClock) -> None:
    with auth_settings(REFRESH_REUSE_GRACE=30):
        first = issue(sign_in(owner.user_id))
        rotated = refresh(https(), first["refresh_token"]).json()
        clock.advance(5)
        again = refresh(https(), first["refresh_token"]).json()
        assert again["refresh_token"] == rotated["refresh_token"]
        assert not AuditEvent.objects.filter(action="auth.token.reuse_detected").exists()
        assert refresh(https(), rotated["refresh_token"]).status_code == 200
        clock.advance(5)
        assert refresh(https(), first["refresh_token"]).status_code == 400  # 후속이 쓰였다


def test_revocation_endpoint_revokes_the_family_and_ignores_unknown(owner: Membership) -> None:
    tokens = issue(sign_in(owner.user_id))
    form = {"token": tokens["refresh_token"], "client_id": "academy-app"}
    assert post_form(https(), "/oauth/revoke", form).status_code == 200
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    unknown = {"token": "nope", "client_id": "academy-app"}
    assert post_form(https(), "/oauth/revoke", unknown).status_code == 200


def test_password_change_revokes_every_family_of_the_user(owner: Membership) -> None:
    tokens = issue(sign_in(owner.user_id))
    revoke_refresh_families(User.objects.get(pk=owner.user_id))
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
    event = AuditEvent.objects.get(action="auth.refresh.revoked")
    assert event.meta == {"reason": "password_changed", "families": 1}


def test_grant_revocation_kills_the_refresh_token(owner: Membership) -> None:
    tokens = issue(sign_in(owner.user_id))
    academy = OAuthClient.objects.get(client_id="academy-app")
    assert issuer.revoke_grants(reason="consent", user_id=owner.user_id, client=academy) == 1
    assert refresh(https(), tokens["refresh_token"]).status_code == 400
