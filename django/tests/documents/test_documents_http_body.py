"""서명 길·문서 Router 의 입력 검증 — 거부는 서비스에 닿기 전이라 DB 없이 본다."""

from collections.abc import Iterator
from types import ModuleType

import pytest
from django.http import HttpRequest
from django.test import Client, override_settings
from django.urls import path
from ninja import NinjaAPI
from ninja.throttling import AnonRateThrottle

from sandcorp_kit.core.api import install
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.documents.http import router

_WHO = Principal(iss="kit:session", sub="1", kind="user", via="web", tenant_id="1")


def _deny(request: HttpRequest) -> None:
    return None


# 앱 전역 `auth`·`throttle` 은 익명 서명자 연산에 걸리지 않는다.
_API = NinjaAPI(
    urls_namespace="kt-documents-body",
    docs_url=None,
    auth=_deny,
    throttle=[AnonRateThrottle("1/d")],
)
install(_API)
_API.add_router("kit/documents/", router(lambda request: _WHO))
_URLS = ModuleType("kit_documents_body_urls")
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]

SIGN = "/kit/documents/sign/x"


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


@pytest.mark.parametrize(
    ("step", "body", "fields"),
    [
        ("verify", "", {"code": ["required"]}),
        ("verify", '{"code": 123456}', {"code": ["required"]}),
        ("verify", "[1]", {}),
        ("verify", "{", {}),
        ("sign", "{}", {"method": ["required"], "consent_version": ["required"]}),
        (
            "sign",
            '{"method": "typed", "consent_version": "1", "image": null, "typed_name": 5}',
            {"image": ["required"], "typed_name": ["required"]},
        ),
        ("sign", '"x"', {}),
    ],
)
def test_signer_bad_bodies_are_400_without_login_or_csrf(
    step: str, body: str, fields: dict[str, list[str]]
) -> None:
    client = Client(enforce_csrf_checks=True)
    for _ in range(2):  # 전역 throttle 을 물려받았다면 두 번째가 429
        got = client.post(f"{SIGN}/{step}", body, content_type="application/json")
        assert (got.status_code, got.json()["error"]) == (400, "invalid_args")
        assert got.json()["fields"] == fields


@pytest.mark.parametrize(
    ("method", "url", "allow"),
    [
        ("put", "/kit/documents/documents", "POST, GET"),
        ("delete", "/kit/documents/documents/1/sign-requests", "POST, GET"),
        ("post", SIGN, "GET"),
        ("get", f"{SIGN}/code", "POST"),
    ],
)
def test_wrong_method_is_405_with_the_allowed_ones(method: str, url: str, allow: str) -> None:
    got = getattr(Client(), method)(url)
    assert (got.status_code, got["Allow"], got.content) == (405, allow, b"")
