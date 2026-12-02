"""db 리프레시 회전의 행 잠금 범위 — 사용자·클라이언트·테넌트 행까지 잠가 순서가 정해진다(#168).

회전은 토큰·패밀리·클라이언트·사용자·테넌트 다섯 행을 한 번에 `FOR UPDATE` 로 잠근다(포트로 옮기기
전 `find_refresh_token` 과 같다). 패밀리 행만 잠그면 리프레시가 GrantVersion 을 기다리는 동안
비활성이 GrantVersion 을 먼저 잡고 패밀리 행을 기다려 둘이 교착한다. 서버 DB(PG·MySQL)에서만 돈다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any, cast

import pytest
from django.contrib.auth.models import User
from django.db import OperationalError, connection, connections, transaction

from sandcorp_kit.auth import issuer
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core import state
from sandcorp_kit.core.models import Tenant
from tests.oauth import HttpsClient, auth_settings, https, issue, oauth_client, refresh, sign_in
from tests.people import member
from tests.state_backends import lock_waiters, wait_for

pytestmark = pytest.mark.django_db(transaction=True)

STEP = 5.0  # 한 단계를 기다리는 한도(초) — 멈춤 방지
POLL = 0.15  # 잠금 대기를 되묻는 간격 — MySQL `innodb_trx` 캐시가 0.1초마다 새로 고쳐진다


@pytest.fixture(autouse=True)
def _server_db() -> None:
    if connection.vendor == "sqlite":
        pytest.skip("행 잠금은 서버 DB 에서만 시험한다")


def _pause_refresh_before_grant_lock(
    monkeypatch: pytest.MonkeyPatch, other_reached_grant: threading.Event
) -> threading.Event:
    """리프레시가 토큰 행을 잠근 뒤 GrantVersion 을 잠그기 직전에 선다 → 서 있음을 알리는 이벤트.

    상대(비활성·정지)가 사건을 낼 때까지 기다린다: GrantVersion 을 잡고 패밀리 폐기로 넘어갔거나
    (교착을 부르는 순서), 리프레시가 쥔 사용자·클라이언트 행에서 막혀 DB 잠금 대기에 들어갔을 때
    (고친 순서)."""
    standing = threading.Event()
    real = issuer.lock_grant_version

    def paused(*args: object, **kwargs: object) -> int:
        standing.set()
        wait_for(
            lambda: other_reached_grant.is_set() or lock_waiters() > 0, timeout=STEP, every=POLL
        )
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(issuer, "lock_grant_version", paused)
    return standing


def _race_refresh_with(
    monkeypatch: pytest.MonkeyPatch,
    token: str,
    disable: Callable[[], None],
    reached_grant: threading.Event,
) -> dict[str, object]:
    standing = _pause_refresh_before_grant_lock(monkeypatch, reached_grant)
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


def test_failed_request_does_not_undo_a_graced_replays_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """유예를 켠 db 에서 요청 1 이 회전 뒤 실패하면 롤백이 되돌린다. 그 롤백을 기다리던 요청 2 가
    같은 토큰으로 회전해 후속(유예라 같은 값)을 받았다면, 요청 1 의 뒤처리가 그 회전을 지우면
    안 된다."""
    install_test_keys()
    oauth_client("academy-app")
    owner = member(Tenant.objects.create(slug="hanbit", name="한빛 수학학원"), "owner", "owner")
    with auth_settings(REFRESH_REUSE_GRACE=30):
        token = issue(sign_in(owner.user_id))["refresh_token"]
        first_minting = threading.Event()
        calls: list[int] = []
        real = issuer.mint_access_token

        def mint(**kwargs: Any) -> str:
            calls.append(1)
            if len(calls) == 1:
                # 요청 1: 회전 뒤 → 요청 2 가 토큰 행 잠금에서 막힐 때까지 기다렸다 실패
                first_minting.set()
                wait_for(lambda: lock_waiters() > 0, timeout=STEP, every=POLL)
                raise RuntimeError("서명 키를 읽지 못했다")
            return real(**kwargs)

        monkeypatch.setattr(issuer, "mint_access_token", mint)
        results: dict[str, object] = {}

        def request(name: str) -> None:
            try:
                # 예외를 응답(500)으로 받는다 — 테스트 클라이언트는 요청 예외를 신호로 퍼뜨려
                # 동시에 도는 다른 요청의 클라이언트가 그 예외를 대신 던지게 한다
                response = refresh(HttpsClient(raise_request_exception=False), token)
                body = response.json() if response.status_code == 200 else {}
                results[name] = (response.status_code, body.get("refresh_token"))
            except BaseException as error:  # 결과로 남겨 주장에서 본다
                results[name] = repr(error)
            finally:
                connections.close_all()

        one = threading.Thread(target=request, args=("one",))
        one.start()
        assert first_minting.wait(STEP)
        two = threading.Thread(target=request, args=("two",))
        two.start()
        one.join(STEP * 2)
        two.join(STEP * 2)

        assert cast("tuple[int, object]", results["one"])[0] == 500
        status, successor = cast("tuple[int, str]", results["two"])
        assert status == 200
        # 요청 2 의 클라이언트가 받은 후속 토큰은 그대로 쓸 수 있다
        assert refresh(https(), successor).status_code == 200
