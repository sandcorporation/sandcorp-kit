"""역할 HTTP 의 본문 검증(`perm.http`) — 거부는 서비스에 닿기 전이라 DB 없이 본다."""

from collections.abc import Iterator
from types import ModuleType

import pytest
from django.test import Client, override_settings
from django.urls import path
from ninja import NinjaAPI

from sandcorp_kit.core.api import install
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.http import router

_WHO = Principal(iss="kit:session", sub="1", kind="user", via="web", tenant_id="1")

_API = NinjaAPI(urls_namespace="kt-perm-body", docs_url=None)
install(_API)
_API.add_router("kit/perm/", router(lambda request: _WHO))
_URLS = ModuleType("kit_perm_body_urls")
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


@pytest.mark.parametrize(
    ("method", "url", "body", "fields"),
    [
        ("post", "roles/", "{}", {"key": ["required"]}),
        ("post", "roles/", '{"key": "vice"}', {"key": ["required"]}),
        ("post", "roles/", '{"from": "admin", "key": 1}', {"key": ["required"]}),
        ("post", "roles/", '{"from": "a", "key": "b", "x": 1}', {"x": ["not_allowed"]}),
        ("patch", "roles/vice/", '{"scopes": "*"}', {"scopes": ["invalid_scope"]}),
        ("patch", "roles/vice/", '{"system": true}', {"system": ["not_allowed"]}),
        ("patch", "roles/vice/", "[]", {}),
        ("post", "roles/", "{", {}),
        ("post", "invites/", "{}", {"role": ["required"]}),
        ("post", "invites/", '{"role": "staff", "x": 1}', {"x": ["not_allowed"]}),
        ("post", "invites/peek/", '{"token": 1}', {"token": ["required"]}),
        ("post", "invites/accept/", "{}", {"token": ["required"]}),
    ],
)
def test_bad_body_keeps_field_codes(
    method: str, url: str, body: str, fields: dict[str, list[str]]
) -> None:
    send = getattr(Client(), method)
    response = send(f"/kit/perm/{url}", body, content_type="application/json")
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_args"
    assert response.json().get("fields", {}) == fields
