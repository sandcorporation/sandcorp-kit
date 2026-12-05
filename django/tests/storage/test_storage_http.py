"""저장소 Router — 서명 주소의 네임스페이스와 올리기 본문 거부. DB 없이 본다.

객체 PUT 이 본문을 조각으로 읽는지는 실제 미들웨어를 거치는 `test_storage.py` 가 본다."""

from collections.abc import Iterator
from types import ModuleType
from urllib.parse import urlsplit

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, override_settings
from django.urls import include, path, resolve
from ninja import NinjaAPI

from sandcorp_kit.core.api import install
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.storage import signing
from sandcorp_kit.storage.http import router

_WHO = Principal(iss="kit:session", sub="1", kind="user", via="web", tenant_id="1")


def _api(namespace: str, prefix: str) -> NinjaAPI:
    api = NinjaAPI(urls_namespace=namespace, docs_url=None)
    install(api)
    api.add_router(prefix, router(lambda request: _WHO))
    return api


def _urlconf(name: str, *patterns: object) -> ModuleType:
    module = ModuleType(name)
    module.urlpatterns = list(patterns)  # type: ignore[attr-defined]
    return module


_FIRST = _api("kt-files", "files/")
_SECOND = _api("kt-files-two", "other/")
_ONE = _urlconf("kt_storage_one", path("x/", _FIRST.urls))
_TWO = _urlconf(
    "kt_storage_two",
    path("x/", _FIRST.urls),
    path("y/", include(([path("", _SECOND.urls)], "outer"))),
)


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_ONE, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


def _signed_path() -> str:
    url = signing.sign("secret", "default", "1/_incoming/A", "GET", 300, None, None)
    return urlsplit(url).path


def test_signed_url_made_without_a_request_resolves_to_the_object_route() -> None:
    found = resolve(_signed_path())
    assert _signed_path() == "/x/files/o/1/_incoming/A"
    assert (found.namespace, found.url_name) == ("kt-files", "kit-storage-object")
    assert found.kwargs == {"key": "1/_incoming/A"}


def test_signed_url_follows_the_configured_namespace_when_mounted_twice() -> None:
    with override_settings(ROOT_URLCONF=_TWO):
        with pytest.raises(ImproperlyConfigured, match="outer:kt-files-two"):
            _signed_path()
        with override_settings(SANDCORP_KIT={"URL_NAMESPACE": "outer:kt-files-two"}):
            assert _signed_path() == "/y/other/o/1/_incoming/A"
            assert resolve(_signed_path()).namespace == "outer:kt-files-two"


@pytest.mark.parametrize(
    ("body", "message", "fields"),
    [
        (
            "",
            "purpose 이 필요하다",
            {key: ["required"] for key in ("purpose", "name", "size", "content_type", "sha256")},
        ),
        (
            '{"purpose": "d", "name": "a", "size": true, "content_type": "t",'
            ' "sha256": "s", "related": null}',
            "size 은 정수",
            {"size": ["required"], "related": ["required"]},
        ),
        ("[]", "JSON 객체가 필요하다", {}),
        ("{", "JSON 본문이 필요하다", {}),
    ],
)
def test_bad_upload_bodies_keep_their_codes(
    body: str, message: str, fields: dict[str, list[str]]
) -> None:
    got = Client().post("/x/files/uploads", body, content_type="application/json")
    assert (got.status_code, got.json()["error"]) == (400, "invalid_args")
    assert (got.json()["message"], got.json()["fields"]) == (message, fields)
