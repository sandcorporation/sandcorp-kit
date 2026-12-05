"""세션 HTTP 의 본문 code·검사 순서·모드 404 — 서비스에 닿기 전에 끝나서 DB 없이 본다."""

import pytest
from django.test import Client, override_settings

JSON = "application/json"


@pytest.mark.parametrize(
    ("url", "body", "fields"),
    [
        ("login/", "", {"username": ["required"], "password": ["required"]}),
        ("login/", '{"username": 1, "password": "", "x": 1}', None),
        ("login/totp/", '{"code": null}', {"code": ["required"]}),
        ("password/reset/", "[]", {}),
        ("password/reset/confirm/", "{", {}),
    ],
)
def test_bad_body_keeps_field_codes(
    url: str, body: str, fields: dict[str, list[str]] | None
) -> None:
    if fields is None:
        fields = {"username": ["required"], "password": ["required"], "x": ["not_allowed"]}
    response = Client().post(f"/kit/auth/{url}", body, content_type=JSON)
    assert (response.status_code, response.json()["error"]) == (400, "invalid_args")
    assert response.json().get("fields", {}) == fields


@pytest.mark.parametrize("url", ["reauth/", "password/", "totp/confirm/"])
def test_login_is_checked_before_the_body(url: str) -> None:
    response = Client().post(f"/kit/auth/{url}", "[]", content_type=JSON)
    assert (response.status_code, response.json()["error"]) == (401, "unauthenticated")


@pytest.mark.parametrize(
    ("method", "url"),
    [("get", "login/"), ("put", "session/"), ("get", "social/google/start/")],
)
def test_mode_off_is_404_before_the_method_check(method: str, url: str) -> None:
    with override_settings(SANDCORP_KIT={"AUTH": {"MODES": ["authorization_server"]}}):
        assert getattr(Client(), method)(f"/kit/auth/{url}").status_code == 404


def test_mode_off_still_asks_for_the_csrf_token_first() -> None:
    with override_settings(SANDCORP_KIT={"AUTH": {"MODES": ["authorization_server"]}}):
        response = Client(enforce_csrf_checks=True).post("/kit/auth/login/")
    assert response.status_code == 403 and b"CSRF" in response.content
