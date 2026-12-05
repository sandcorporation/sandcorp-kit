"""코어 HTTP(`core.http`) — 생존 검사의 메서드와 운영 설정 본문 검증. DB 없음."""

from collections.abc import Iterator
from types import ModuleType

import pytest
from django.test import Client, override_settings
from django.urls import path
from ninja import NinjaAPI

from sandcorp_kit.core.api import install
from sandcorp_kit.core.http import health_router, ops_router
from sandcorp_kit.core.principal import Principal

_WHO = Principal(iss="kit:session", sub="1", kind="user", via="web")

_API = NinjaAPI(urls_namespace="kt-core-http", docs_url=None)
install(_API)
_API.add_router("", health_router())
_API.add_router("kit/ops/", ops_router(lambda request: _WHO))
_URLS = ModuleType("kit_core_http_urls")
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


def test_healthz_answers_get_and_head_only() -> None:
    client = Client()
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.head("/healthz").status_code == 200
    refused = client.delete("/healthz")
    assert refused.status_code == 405
    assert set(refused["Allow"].replace(" ", "").split(",")) == {"GET", "HEAD"}


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ("{}", {"values": ["required"]}),
        ('{"values": {}}', {"values": ["required"]}),
        ('{"values": [1]}', {"values": ["required"]}),
        ('{"values": {"a": 1}, "reason": 1}', {"reason": ["invalid"]}),
        ('{"values": {"a": 1}, "tenant": 1}', {"tenant": ["invalid"]}),
        ('{"values": {"a": 1}, "force": true}', {"force": ["not_allowed"]}),
    ],
)
def test_ops_patch_bad_body(body: str, fields: dict[str, list[str]]) -> None:
    response = Client().patch("/kit/ops/settings", body, content_type="application/json")
    assert response.status_code == 400
    assert (response.json()["error"], response.json()["fields"]) == ("invalid_args", fields)
