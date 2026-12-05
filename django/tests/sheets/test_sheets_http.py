"""가져오기 Router — 올리기 검사 순서와 확정 본문의 경계. 서비스는 갈아 끼워 DB 없이 본다."""

from collections.abc import Iterator
from types import ModuleType, SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpRequest
from django.test import Client, override_settings
from django.urls import path
from ninja import NinjaAPI

from sandcorp_kit.core.api import install
from sandcorp_kit.core.errors import Conflict, Unauthenticated
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.sheets import http, importing

_WHO = Principal(iss="kit:session", sub="1", kind="user", via="web", tenant_id="1")


def _principal_of(request: HttpRequest) -> Principal:
    if request.headers.get("X-Who") != "ok":
        raise Unauthenticated("로그인이 필요하다")
    return _WHO


_API = NinjaAPI(urls_namespace="kt-sheets-http", docs_url=None)
install(_API)
_API.add_router("s/", http.router(_principal_of))
_URLS = ModuleType("kit_sheets_http_urls")
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]

OK = {"X-Who": "ok"}


@pytest.fixture(autouse=True)
def _mounted(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(http, "registered", lambda key: object() if key == "known" else None)
    monkeypatch.setattr(http, "MAX_BYTES", 3)
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


def test_upload_checks_the_spec_then_login_then_file_then_size() -> None:
    anonymous, who = Client(), Client(headers=OK)
    assert anonymous.post("/s/specs/nope/imports").status_code == 404
    assert anonymous.post("/s/specs/known/imports").status_code == 401
    missing = who.post("/s/specs/known/imports", {"file": "not a file"})
    assert missing.json() == {
        "error": "invalid_args",
        "message": "file 이 필요하다",
        "fields": {"file": ["required"]},
    }
    big = who.post("/s/specs/known/imports", {"file": SimpleUploadedFile("a.xlsx", b"1234")})
    assert (big.status_code, big.json()["error"]) == (413, "file_too_large")


@pytest.mark.parametrize("body", ["[]", "null", '"valid_only"', '{"mode": "x"}', '{"mode": null}'])
def test_commit_never_falls_back_to_the_default_mode_for_a_wrong_body(body: str) -> None:
    got = Client(headers=OK).post("/s/imports/1/commit", body, content_type="application/json")
    assert (got.status_code, got.json()["error"]) == (400, "invalid_args")
    assert (got.json()["message"], got.json()["fields"]) == (
        "mode 가 틀렸다",
        {"mode": ["invalid_choice"]},
    )


@pytest.mark.parametrize(
    ("body", "mode"),
    [("", "all_or_nothing"), ("{}", "all_or_nothing"), ('{"mode": "valid_only"}', "valid_only")],
)
def test_commit_passes_the_mode_to_the_service(
    monkeypatch: pytest.MonkeyPatch, body: str, mode: str
) -> None:
    seen: list[str] = []

    def commit(principal: Principal, spec: object, job_id: str, mode: str) -> None:
        seen.append(mode)
        raise Conflict("여기까지")

    monkeypatch.setattr(importing, "get_job", lambda p, i: SimpleNamespace(spec_key="known"))
    monkeypatch.setattr(importing, "commit", commit)
    got = Client(headers=OK).post("/s/imports/1/commit", body, content_type="application/json")
    assert (got.status_code, seen) == (409, [mode])
