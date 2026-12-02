"""db 리프레시 회전의 행 잠금 범위 — 사용자·클라이언트·테넌트 행까지 잠가 순서가 정해진다(#168).

회전은 토큰·패밀리·클라이언트·사용자·테넌트 다섯 행을 한 번에 `FOR UPDATE` 로 잠근다(포트로 옮기기
전 `find_refresh_token` 과 같다). 패밀리 행만 잠그면 리프레시가 GrantVersion 을 기다리는 동안
비활성이 GrantVersion 을 먼저 잡고 패밀리 행을 기다려 둘이 교착한다. 서버 DB(PG·MySQL)에서만 돈다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import pytest
from django.contrib.auth.models import User
from django.db import OperationalError, connection, connections, transaction

from sandcorp_kit.auth import issuer
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core import state
from sandcorp_kit.core.models import Tenant
from tests.oauth import https, issue, oauth_client, refresh, sign_in
from tests.people import member

pytestmark = pytest.mark.django_db(transaction=True)

STEP = 5.0  # 한 단계를 기다리는 한도(초) — 멈춤 방지
# 비활성이 GrantVersion 을 잡을 틈. 고친 코드에서는 비활성이 사용자 행에서 막혀 끝까지 기다린다.
DEADLOCK_WINDOW = 0.5


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("행 잠금은 서버 DB 에서만 시험한다")


def _pause_refresh_before_grant_lock(
    monkeypatch: pytest.MonkeyPatch, other_reached_grant: threading.Event, *, window: float
) -> threading.Event:
    """리프레시가 토큰 행을 잠근 뒤 GrantVersion 을 잠그기 직전에 선다 → 서 있음을 알리는 이벤트."""
    standing = threading.Event()
    real = issuer.lock_grant_version

    def paused(*args: object, **kwargs: object) -> int:
        standing.set()
        other_reached_grant.wait(window)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(issuer, "lock_grant_version", paused)
    return standing


def _race_refresh_with(
    monkeypatch: pytest.MonkeyPatch,
    token: str,
    disable: Callable[[], None],
    reached_grant: threading.Event,
) -> dict[str, object]:
    standing = _pause_refresh_before_grant_lock(monkeypatch, reached_grant, window=DEADLOCK_WINDOW)
    results: dict[str, object] = {}

    def refreshing() -> None:
        try:
            results["refresh"] = refresh(https(), token).status_code
        except BaseException as error:  # 결과로 남겨 주장에서 본다
            results["refresh"] = repr(error)
        finally:
            connections.close_all()

    def disabling() -> None:
        standing.wait(STEP)
        try:
            with transaction.atomic():
                disable()
            results["disable"] = "ok"
        except OperationalError as error:
            results["disable"] = repr(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=refreshing), threading.Thread(target=disabling)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(STEP * 2)
    return results


def _signal_when_revoking(monkeypatch: pytest.MonkeyPatch, reached_grant: threading.Event) -> None:
    """비활성·정지가 GrantVersion 을 잡고 패밀리 폐기로 넘어간 때를 알린다."""
    store = state.refresh_store()
    real = store.revoke_matching

    def signalled(**kwargs: object) -> int:
        reached_grant.set()
        return real(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "revoke_matching", signalled)


def test_refresh_and_user_deactivation_do_not_deadlock(monkeypatch: pytest.MonkeyPatch) -> None:
    install_test_keys()
    oauth_client("academy-app")
    owner = member(Tenant.objects.create(slug="hanbit", name="한빛 수학학원"), "owner", "owner")
    token = issue(sign_in(owner.user_id))["refresh_token"]
    reached_grant = threading.Event()
    _signal_when_revoking(monkeypatch, reached_grant)

    def deactivate() -> None:
        user = User.objects.get(pk=owner.user_id)
        user.is_active = False
        user.save()

    results = _race_refresh_with(monkeypatch, token, deactivate, reached_grant)
    assert results == {"refresh": 200, "disable": "ok"}
    assert refresh(https(), token).status_code == 400  # 비활성의 폐기는 남았다


def test_refresh_and_client_suspension_do_not_deadlock(monkeypatch: pytest.MonkeyPatch) -> None:
    install_test_keys()
    client = oauth_client("academy-app")
    owner = member(Tenant.objects.create(slug="hanbit", name="한빛 수학학원"), "owner", "owner")
    token = issue(sign_in(owner.user_id))["refresh_token"]
    reached_grant = threading.Event()
    _signal_when_revoking(monkeypatch, reached_grant)

    def suspend() -> None:
        row = OAuthClient.objects.get(pk=client.pk)
        row.active = False
        row.save()

    results = _race_refresh_with(monkeypatch, token, suspend, reached_grant)
    assert results == {"refresh": 200, "disable": "ok"}
