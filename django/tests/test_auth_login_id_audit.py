"""`AUTH["LOGIN_ID_IN_AUDIT"]` — 로그인 실패·잠금 감사의 아이디 칸(raw·hash·omit), 입구마다.

입구: HTTP `login/`·`login/totp/`·`reauth/`, `login_password` 직접 호출.
까닭: 잘못된 비밀번호·없는 아이디·비활성 사용자·잠금·TOTP 코드 틀림.
"""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.core.checks import Error
from django.http import HttpRequest
from django.test import Client, RequestFactory, override_settings

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import session
from sandcorp_kit.auth.checks import check_login_id_in_audit
from sandcorp_kit.auth.crypto import encrypt, hash_secret
from sandcorp_kit.auth.errors import InvalidCredentials, LoginLocked
from sandcorp_kit.auth.models import LoginFailure, TotpDevice
from sandcorp_kit.auth.totp import new_totp_secret
from sandcorp_kit.core.clock import FixedClock, use_clock

pytestmark = pytest.mark.django_db

PASSWORD = "correct-horse-battery"
NAME = "yunseo"
# 아이디 칸에 비밀번호를 잘못 넣은 모양.
PASTED = "Hunter2-Pasted-In-ID-Field"
ENTRANCES = ["http", "direct"]


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))) as fixed:
        yield fixed  # type: ignore[misc]


@pytest.fixture
def user() -> User:
    return User.objects.create_user(NAME, "u@example.test", PASSWORD)


def _mode(
    settings: Any, mode: str | None
) -> Any:  # Any: pytest-django settings 픽스처·override 문맥
    kit = {**settings.SANDCORP_KIT}
    auth = {k: v for k, v in kit["AUTH"].items() if k != "LOGIN_ID_IN_AUDIT"}
    if mode is not None:
        auth["LOGIN_ID_IN_AUDIT"] = mode
    return override_settings(SANDCORP_KIT={**kit, "AUTH": auth})


def _http_login(username: str, password: str = "x") -> int:
    body = {"username": username, "password": password}
    response = Client().post("/kit/auth/login/", body, content_type="application/json")
    return response.status_code


def _direct_login(username: str, password: str = "x") -> None:
    request: HttpRequest = RequestFactory().post("/kit/auth/login/")
    session.login_password(request, username, password)


def _fail(entrance: str, username: str, password: str = "x") -> None:
    if entrance == "http":
        assert _http_login(username, password) in (401, 429)
    else:
        with pytest.raises((InvalidCredentials, LoginLocked)):
            _direct_login(username, password)


def _rows() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action="auth.login.failed"))


def _everything(row: AuditEvent) -> str:
    """행의 모든 칸을 글자로 — 원문이 어디에도 없는지 본다."""
    return repr({f.name: getattr(row, f.name) for f in AuditEvent._meta.concrete_fields})


def _with_totp(user: User) -> None:
    secret = encrypt(new_totp_secret().encode())
    TotpDevice.objects.create(user=user, secret_encrypted=secret, confirmed=True)


# raw (기본) ----------------------------------------------------------------------


@pytest.mark.parametrize("mode", [None, "raw"])
@pytest.mark.parametrize("entrance", ENTRANCES)
def test_raw_keeps_current_behaviour(
    settings: Any, user: User, mode: str | None, entrance: str
) -> None:
    with _mode(settings, mode):
        _fail(entrance, "Yunseo ")
    (row,) = _rows()
    assert row.meta == {"username": "Yunseo ", "reason": "bad_password"}


def test_raw_truncates_to_150(settings: Any, user: User) -> None:
    with _mode(settings, "raw"):
        _fail("direct", "k" * 400)
    assert _rows()[0].meta["username"] == "k" * 150


# hash·omit — 입구 × 까닭 ----------------------------------------------------------


@pytest.mark.parametrize("mode", ["hash", "omit"])
@pytest.mark.parametrize("entrance", ENTRANCES)
@pytest.mark.parametrize(
    ("username", "password"),
    [(NAME, "x"), (PASTED, "x"), ("gone-user", PASSWORD)],
    ids=["wrong_password", "unknown_user", "inactive_user"],
)
def test_failed_login_has_no_raw_id(
    settings: Any,
    user: User,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    entrance: str,
    username: str,
    password: str,
) -> None:
    User.objects.create_user("gone-user", "g@example.test", PASSWORD, is_active=False)
    with _mode(settings, mode), caplog.at_level(logging.DEBUG):
        _fail(entrance, username, password)
    (row,) = _rows()
    assert row.meta["reason"] == "bad_password"
    assert username not in _everything(row)
    assert username not in caplog.text
    if mode == "omit":
        assert row.meta == {"reason": "bad_password"}
    else:
        assert set(row.meta) == {"username_hash", "reason"}
        assert len(str(row.meta["username_hash"])) == 64


@pytest.mark.parametrize("mode", ["hash", "omit"])
@pytest.mark.parametrize("entrance", ENTRANCES)
def test_pasted_password_in_id_field_never_stored(
    settings: Any, user: User, caplog: pytest.LogCaptureFixture, mode: str, entrance: str
) -> None:
    """아이디 칸에 비밀번호 모양 문자열 — 감사 행·보안 기록·로그·오류·응답 어디에도 원문이 없다."""
    with _mode(settings, mode), caplog.at_level(logging.DEBUG):
        if entrance == "http":
            response = Client().post(
                "/kit/auth/login/",
                {"username": PASTED, "password": PASTED},
                content_type="application/json",
            )
            leaked = response.content.decode()
        else:
            with pytest.raises(InvalidCredentials) as caught:
                _direct_login(PASTED, PASTED)
            leaked = repr(caught.value) + str(caught.value)
    assert PASTED not in leaked
    assert PASTED not in caplog.text
    assert AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).exists()
    for row in AuditEvent.objects.all():  # 보안 기록 전부
        assert PASTED.lower() not in _everything(row).lower()


@pytest.mark.parametrize("mode", ["hash", "omit"])
@pytest.mark.parametrize("entrance", ENTRANCES)
def test_lock_rejection_has_no_raw_id(
    settings: Any, user: User, clock: FixedClock, mode: str, entrance: str
) -> None:
    with _mode(settings, mode):
        for _ in range(5):
            _fail("direct", PASTED)
        _fail(entrance, PASTED)  # 잠금 거절(`_check_lock`)
    rows = _rows()
    assert sorted(r.meta["reason"] for r in rows) == ["bad_password"] * 5 + ["locked"]
    for row in rows:
        assert row.kind == AuditEvent.Kind.SECURITY
        assert PASTED.lower() not in _everything(row).lower()
        assert ("username_hash" in row.meta) is (mode == "hash")
        assert "username" not in row.meta


def test_lock_still_counts_with_hash_and_omit(settings: Any, user: User, clock: FixedClock) -> None:
    for mode in ("hash", "omit"):
        LoginFailure.objects.all().delete()
        with _mode(settings, mode):
            for _ in range(5):
                assert _http_login(NAME) == 401
            assert _http_login(NAME, PASSWORD) == 429  # 맞는 비밀번호도 잠긴다


def test_hash_is_stable_per_id_and_not_the_lock_key(
    settings: Any, user: User, clock: FixedClock
) -> None:
    with _mode(settings, "hash"):
        _fail("direct", NAME)
        _fail("direct", f" {NAME.upper()} ")
        _fail("direct", "other")
    hashes = [str(r.meta["username_hash"]) for r in _rows()]
    assert len(hashes) == 3
    assert len(set(hashes)) == 2  # 같은 아이디(공백·대소문자 무시)는 같은 값
    (a,) = [h for h in set(hashes) if hashes.count(h) == 2]
    assert a == hash_secret(f"audit-login:{NAME}")
    assert a != hash_secret(f"login:{NAME}")  # 잠금 표 키와 다르다
    assert a not in set(LoginFailure.objects.values_list("key", flat=True))


# TOTP·재인증 입구 ----------------------------------------------------------------


@pytest.mark.parametrize("mode", ["hash", "omit"])
def test_bad_totp_code_has_no_raw_id(
    settings: Any, user: User, clock: FixedClock, mode: str
) -> None:
    _with_totp(user)
    client = Client()
    with _mode(settings, mode):
        step = client.post(
            "/kit/auth/login/",
            {"username": NAME, "password": PASSWORD},
            content_type="application/json",
        )
        assert step.json() == {"status": "totp_required"}
        bad = client.post(
            "/kit/auth/login/totp/", {"code": "000000"}, content_type="application/json"
        )
        assert bad.status_code == 401
    (row,) = _rows()
    assert row.meta["reason"] == "bad_totp"
    assert NAME not in _everything(row)
    assert ("username_hash" in row.meta) is (mode == "hash")
    assert "username" not in row.meta


@pytest.mark.parametrize("mode", ["hash", "omit"])
def test_reauth_failure_has_no_raw_id(
    settings: Any, user: User, clock: FixedClock, mode: str
) -> None:
    client = Client()
    client.force_login(user)
    with _mode(settings, mode):
        response = client.post(
            "/kit/auth/reauth/", {"password": "wrong"}, content_type="application/json"
        )
    assert response.status_code == 401
    (row,) = _rows()
    # 행위자 표시(`display`)는 로그인한 본인의 칸이지 입력 원문이 아니다 — `meta` 만 본다.
    assert NAME not in repr(row.meta)
    assert ("username_hash" in row.meta) is (mode == "hash")
    assert "username" not in row.meta


# 성공 경로 ------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [None, "hash", "omit"])
def test_success_records_no_login_id(settings: Any, user: User, mode: str | None) -> None:
    with _mode(settings, mode):
        assert _http_login(NAME, PASSWORD) == 200
    (row,) = AuditEvent.objects.filter(action="auth.login.succeeded")
    assert row.meta == {"method": "password"}
    assert NAME not in _everything(row)


# 해시 사슬 ------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["raw", "hash", "omit"])
def test_chain_verifies_with_chain_on(settings: Any, user: User, mode: str) -> None:
    assert settings.SANDCORP_KIT["AUDIT"]["HASH_CHAIN"] is True
    with _mode(settings, mode):
        _fail("http", NAME)
        _fail("direct", PASTED)
        assert _http_login(NAME, PASSWORD) == 200
    assert AuditEvent.objects.exclude(chain="").exists()
    results = list(chain.verify())
    assert results
    assert all(broken is None for _, _, broken in results)


# 기동 시 시스템 검사 --------------------------------------------------------------


@pytest.mark.parametrize("mode", [None, "raw", "hash", "omit"])
def test_check_accepts_known_values(settings: Any, mode: str | None) -> None:
    with _mode(settings, mode):
        assert check_login_id_in_audit() == []


@pytest.mark.parametrize("bad", ["HASH", "", "none", None, ["hash"], 1])
def test_check_rejects_unknown_values_at_startup(settings: Any, bad: object) -> None:
    kit = {**settings.SANDCORP_KIT}
    with override_settings(SANDCORP_KIT={**kit, "AUTH": {**kit["AUTH"], "LOGIN_ID_IN_AUDIT": bad}}):
        (error,) = check_login_id_in_audit()
    assert isinstance(error, Error)
    assert error.id == "kit_auth.E002"


def test_unknown_value_at_runtime_stores_nothing(settings: Any, user: User) -> None:
    """검사를 건너뛴 채 잘못된 값이 와도 원문을 남기지 않는 쪽으로 닫힌다."""
    kit = {**settings.SANDCORP_KIT}
    with override_settings(
        SANDCORP_KIT={**kit, "AUTH": {**kit["AUTH"], "LOGIN_ID_IN_AUDIT": "oops"}}
    ):
        _fail("direct", PASTED)
    (row,) = _rows()
    assert row.meta == {"reason": "bad_password"}


# 설정 형식 오류(`AUTH` 가 dict 가 아님) -------------------------------------------------

BAD_AUTH: list[object] = [[{"LOGIN_ID_IN_AUDIT": "omit"}], "omit", 5, None]


@pytest.mark.parametrize("bad", BAD_AUTH)
def test_check_rejects_a_non_mapping_auth_section(settings: Any, bad: object) -> None:
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUTH": bad}):
        (error,) = check_login_id_in_audit()
    assert isinstance(error, Error)
    assert error.id == "kit_auth.E002"


@pytest.mark.parametrize("bad", BAD_AUTH)
def test_non_mapping_auth_section_at_runtime_never_leaves_the_raw_id(
    settings: Any, bad: object
) -> None:
    """검사를 건너뛴 기동에서 `AUTH` 형식이 틀려도 아이디 칸은 omit 으로 닫힌다."""
    with override_settings(SANDCORP_KIT={**settings.SANDCORP_KIT, "AUTH": bad}):
        assert session._audit_meta(PASTED) == {}
