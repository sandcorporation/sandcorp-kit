"""접속기록 질의 검증(`privacy.http`) — 거부는 서비스에 닿기 전이라 DB 없이 본다."""

from collections.abc import Iterator
from dataclasses import replace
from types import ModuleType

import pytest
from django.http import HttpRequest
from django.test import Client, override_settings
from django.urls import path
from ninja import NinjaAPI

from sandcorp_kit.core.api import install
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.privacy.http import KitPrivacyAccessLogQuery, router

_READER = Principal(
    iss="kit:session",
    sub="1",
    kind="user",
    via="web",
    tenant_id="1",
    scopes=frozenset({"privacy.read"}),
)


def _principal_of(request: HttpRequest) -> Principal:
    if "X-No-Scope" in request.headers:
        return replace(_READER, scopes=frozenset())
    return _READER


_API = NinjaAPI(urls_namespace="kt-privacy-query", docs_url=None)
install(_API)
_API.add_router("kit/privacy/", router(_principal_of))
_URLS = ModuleType("kit_privacy_query_urls")
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("page=0", "page"),
        ("page=%202", "page"),
        ("page=%2B2", "page"),
        ("page=2.0", "page"),
        ("page=100001", "page"),
        ("page=1&page=2", "page"),
        ("size=10", "size"),
        ("action=erase", "action"),
        ("since=yesterday", "since"),
        ("until=2026-13-01", "until"),
    ],
)
def test_bad_query_is_invalid_filter(query: str, field: str) -> None:
    response = Client().get(f"/kit/privacy/access-log?{query}")
    assert response.status_code == 400
    body = response.json()
    assert (body["error"], body["fields"]) == ("invalid_filter", {field: ["invalid_filter"]})


def test_review_does_not_take_log_filters() -> None:
    response = Client().get("/kit/privacy/access-review?page=2")
    assert response.status_code == 400
    assert response.json()["fields"] == {"page": ["invalid_filter"]}


def test_good_query_values_pass() -> None:
    query = KitPrivacyAccessLogQuery.model_validate(
        {"page": "2", "action": "export", "since": "2026-03-01"}
    )
    since, until = query.period()
    assert (query.page, query.action, until) == ("2", "export", None)
    assert since is not None and since.date().isoformat() == "2026-03-01"


@pytest.mark.django_db
def test_page_two_of_empty_log() -> None:
    reader = Client().get("/kit/privacy/access-log?page=2")
    assert reader.status_code == 200
    assert reader.json() == {"items": [], "total": 0, "page": 2, "page_size": 50}


@pytest.mark.django_db
def test_scope_is_checked_before_the_query() -> None:
    response = Client().get("/kit/privacy/access-log?page=0", headers={"X-No-Scope": "1"})
    assert (response.status_code, response.json()["error"]) == (403, "insufficient_scope")
