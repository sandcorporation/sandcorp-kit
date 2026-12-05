"""문의 Router 의 입구 — 끝 빗금 길의 CSRF, 접수의 조건부 CSRF. DB 없음(거절만 본다)."""

import pytest
from django.conf import settings
from django.test import Client, override_settings

_PATHS = [
    f"/kit/inquiry/{path}{slash}"
    for path in ("1", "1/answer", "1/close", "1/reply")
    for slash in ("", "/")
]


@override_settings(ROOT_URLCONF="config.urls", MIDDLEWARE=[])
@pytest.mark.parametrize("path", _PATHS)
def test_both_slash_forms_refuse_a_post_without_a_csrf_token(path: str) -> None:
    response = Client(enforce_csrf_checks=True).post(path)
    assert response.status_code == 403 and b"CSRF" in response.content


@override_settings(ROOT_URLCONF="config.urls", MIDDLEWARE=[])
def test_submit_with_a_session_cookie_needs_a_token_before_the_body_is_read() -> None:
    client = Client(enforce_csrf_checks=True)
    client.cookies[settings.SESSION_COOKIE_NAME] = "x"
    response = client.post("/kit/inquiry/submit/", data="{", content_type="application/json")
    assert (response.status_code, response.json()["error"]) == (403, "csrf_failed")


@override_settings(ROOT_URLCONF="config.urls", MIDDLEWARE=[])
def test_submit_without_a_session_cookie_passes_to_the_body() -> None:
    response = Client(enforce_csrf_checks=True).post(
        "/kit/inquiry/submit/", data="[]", content_type="application/json"
    )
    assert (response.status_code, response.json()["error"]) == (400, "invalid_args")
