"""`kit_auth.W001`(세션 쿠키 `Secure`)은 배포 점검 전용이다(#133) — W002·W003 은 일반 점검."""

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from sandcorp_kit.auth.checks import check_session_cookie_secure, check_session_cookies


def _ids(*, deploy: bool) -> set[str]:
    return {m.id for m in run_checks(include_deployment_checks=deploy) if m.id}


def test_secure_warning_is_deploy_only() -> None:
    with override_settings(SESSION_COOKIE_SECURE=False):
        assert "kit_auth.W001" not in _ids(deploy=False)  # 일반 check
        assert "kit_auth.W001" in _ids(deploy=True)  # check --deploy


def test_secure_cookie_has_no_warning_on_either_run() -> None:
    with override_settings(SESSION_COOKIE_SECURE=True):
        assert "kit_auth.W001" not in _ids(deploy=False)
        assert "kit_auth.W001" not in _ids(deploy=True)
        assert check_session_cookie_secure() == []


@pytest.mark.parametrize(
    ("setting", "value", "code"),
    [
        ("SESSION_COOKIE_HTTPONLY", False, "kit_auth.W002"),
        ("SESSION_COOKIE_SAMESITE", None, "kit_auth.W003"),
    ],
)
def test_httponly_and_samesite_still_warn_on_plain_check(
    setting: str, value: object, code: str
) -> None:
    with override_settings(SESSION_COOKIE_SECURE=False, **{setting: value}):
        assert code in _ids(deploy=False)
        assert "kit_auth.W001" not in {m.id for m in check_session_cookies()}
