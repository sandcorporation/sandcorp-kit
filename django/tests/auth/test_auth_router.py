"""OAuth·보호 자원 Router 길(#311) — CSRF 를 면제한 POST 와 보호 자원의 슬래시 길."""

from __future__ import annotations

import copy

import pytest
from django.conf import settings
from django.test import Client, override_settings

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("url", "status"),
    [("/oauth/token", 400), ("/oauth/revoke", 401), ("/oauth/userinfo", 401)],
)
def test_client_endpoints_do_not_ask_for_a_csrf_token(url: str, status: int) -> None:
    response = Client(enforce_csrf_checks=True).post(url, {}, secure=True)
    assert (response.status_code, b"CSRF" in response.content) == (status, False)


def test_protected_resource_answers_the_same_with_and_without_the_slash() -> None:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    kit["AUTH"]["RESOURCES"] = ["https://api.academy.test/"]  # type: ignore[index]
    with override_settings(SANDCORP_KIT=kit):
        bare = Client().get("/.well-known/oauth-protected-resource")
        slash = Client().get("/.well-known/oauth-protected-resource/")
    assert (bare.status_code, slash.status_code) == (200, 200)
    assert bare.content == slash.content
