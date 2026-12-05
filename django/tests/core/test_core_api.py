"""ninja 바탕(`core.api`)·`kit_reverse` — `api.urls` 를 붙인 URLconf 에 sync·async 요청. DB 없음.

pr-check 의 `nodb` 잡이 ninja 최저판(1.7.0)으로 이 파일을 한 번 더 돌린다.
"""

import asyncio
import json
import os
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import ninja
import pytest
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.db import connections
from django.http import HttpRequest, HttpResponse
from django.test import AsyncClient, Client, override_settings
from django.urls import NoReverseMatch, include, path, resolve
from django.views.decorators.csrf import ensure_csrf_cookie
from ninja import NinjaAPI, Query, Router, Schema
from ninja.decorators import decorate_view
from pydantic import ConfigDict, field_validator

from sandcorp_kit.core.api import (
    JsonBody,
    KitIn,
    KitOut,
    KnownQuery,
    errors,
    field_error,
    install,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.checks import check_ninja_install
from sandcorp_kit.core.errors import KitConfigError, NotFound, Unauthenticated
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.reverse import kit_namespaces, kit_reverse


class ItemIn(KitIn):
    model_config = ConfigDict(extra="forbid")

    name: str
    qty: int = 1
    kind: str = "a"

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if value not in ("a", "b"):
            raise field_error("invalid_choice", "고를 수 없는 값")
        return value


class ItemQuery(KnownQuery):
    page: int = 1


class ItemOut(KitOut):
    name: str
    note: str | None = None


class AppIn(Schema):
    n: int


class AppFailure(Exception):
    pass


def _signed(request: HttpRequest) -> str:
    if request.headers.get("X-Who") != "ok":
        raise Unauthenticated("로그인이 필요하다")
    return "ok"


def _closed_mode() -> None:
    raise NotFound("세션 로그인이 꺼져 있다")


_OPEN: dict[str, Any] = {"auth": None, "throttle": [], "response": {200: ItemOut}}


def _routes() -> Router:
    routes = kit_router("t")

    @routes.post(
        "items/",
        auth=_signed,
        throttle=[],
        response={200: ItemOut, **errors(400, 401)},
        operation_id="createItem",
        url_name="kit-t-items",
    )
    def create(request: HttpRequest, payload: JsonBody[ItemIn] = object_body()) -> dict[str, Any]:
        return {"name": payload.name}

    @routes.get("items/", operation_id="listItems", url_name="kit-t-items", **_OPEN)
    @decorate_view(ensure_csrf_cookie)
    def listing(request: HttpRequest, query: Query[ItemQuery]) -> dict[str, Any]:
        return {"name": str(query.page), "note": None}

    @routes.post("aitems/", operation_id="createAsync", url_name="kit-t-aitems", **_OPEN)
    async def acreate(request: HttpRequest) -> dict[str, Any]:
        return {"name": "async"}

    @routes.post("hook/", operation_id="hook", url_name="kit-t-hook", **_OPEN)
    def hook(request: HttpRequest) -> dict[str, Any]:
        return {"name": "hook"}

    @routes.get("stream/", operation_id="stream", url_name="kit-t-stream", **_OPEN)
    def stream(request: HttpRequest) -> dict[str, Any]:
        return {"name": "stream"}

    @routes.get("broken/{how}/", operation_id="broken", url_name="kit-t-broken", **_OPEN)
    def broken(request: HttpRequest, how: str) -> dict[str, Any]:
        if how == "config":
            raise KitConfigError("설정이 틀렸다")
        if how == "denied":
            raise PermissionDenied
        if how == "model":
            raise ValidationError({"name": ValidationError("x", code="taken")})
        return {"name": "ok", "extra": "응답에 없는 칸"}

    @routes.post("atomic/", operation_id="atomic", url_name="kit-t-atomic", **_OPEN)
    def atomic(request: HttpRequest) -> dict[str, Any]:
        Tenant.objects.create(slug="rolled-back", name="x")
        raise NotFound("쓰고 나서 실패")

    return seal(routes, exempt=("hook/",), non_atomic=("stream/",))


def _gated() -> Router:
    routes = kit_router("g")

    @routes.post("", operation_id="gatedPost", url_name="kit-g", **_OPEN)
    def post(request: HttpRequest) -> dict[str, Any]:
        return {"name": "열림"}

    return seal(routes, gate=_closed_mode)


def _app_routes() -> Router:
    routes = Router()

    @routes.post("app/")
    def app_input(request: HttpRequest, payload: AppIn) -> dict[str, int]:
        return {"n": payload.n}

    @routes.get("app-error/")
    def app_error(request: HttpRequest) -> None:
        raise AppFailure

    return routes


ROUTES = _routes()
GATED = _gated()
API = NinjaAPI(urls_namespace="kt-one", docs_url=None)
OTHER = NinjaAPI(urls_namespace="kt-two", docs_url=None)
for _api in (API, OTHER):
    install(_api)
    install(_api)  # 겹쳐 감싸지 않는다
    _api.add_router("t/", ROUTES)
    _api.add_router("gated/", GATED)
API.add_router("", _app_routes())


@API.exception_handler(AppFailure)  # install 뒤에 등록한 앱 처리기
def _app_failure(request: HttpRequest, exc: AppFailure) -> HttpResponse:
    return HttpResponse(b"app", status=418)


def _urlconf(name: str, patterns: list[Any]) -> ModuleType:
    module = ModuleType(name)
    module.urlpatterns = patterns  # type: ignore[attr-defined]
    return module


_ONE = _urlconf("kit_api_one", [path("", API.urls)])
_TWO = _urlconf(
    "kit_api_two",
    [path("", API.urls), path("o/", include(([path("v2/", OTHER.urls)], "outer")))],
)


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_ONE, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


def _send(
    method: str, url: str, *, csrf: bool = False, asynchronous: bool = False, **kwargs: Any
) -> HttpResponse:
    if asynchronous:
        client = AsyncClient(enforce_csrf_checks=csrf)
        return asyncio.run(getattr(client, method)(url, **kwargs))  # type: ignore[no-any-return]
    return getattr(Client(enforce_csrf_checks=csrf), method)(url, **kwargs)  # type: ignore[no-any-return]


def _post(url: str, body: str, who: str = "ok") -> HttpResponse:
    return _send("post", url, data=body, content_type="application/json", headers={"X-Who": who})


def test_ninja_is_the_version_this_run_expects() -> None:
    expected = os.environ.get("KIT_EXPECT_NINJA")
    if expected:
        assert ninja.__version__ == expected


@pytest.mark.parametrize("asynchronous", [False, True], ids=["wsgi", "asgi"])
@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("post", "/t/items/"),  # 보통 길
        ("delete", "/t/items/"),  # 405 길
        ("post", "/t/aitems/"),  # async 연산
        ("put", "/t/aitems/"),  # async 405 길
        ("post", "/gated/"),  # 모드 꺼짐
        ("delete", "/gated/"),
    ],
)
def test_unsafe_requests_without_a_token_are_403_first(
    method: str, url: str, asynchronous: bool
) -> None:
    response = _send(method, url, csrf=True, asynchronous=asynchronous)
    assert response.status_code == 403


def test_a_token_passes_and_an_exempt_path_needs_none() -> None:
    client = Client(enforce_csrf_checks=True)
    client.get("/t/items/")
    token = client.cookies["csrftoken"].value
    response = client.post(
        "/t/items/",
        data='{"name": "x"}',
        content_type="application/json",
        headers={"X-CSRFToken": token, "X-Who": "ok"},
    )
    assert response.status_code == 200
    assert _send("post", "/t/hook/", csrf=True).status_code == 200


@pytest.mark.parametrize("asynchronous", [False, True], ids=["wsgi", "asgi"])
@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_a_closed_mode_is_404_for_every_method(method: str, asynchronous: bool) -> None:
    response = _send(method, "/gated/", asynchronous=asynchronous)
    assert response.status_code == 404
    assert json.loads(response.content) == {
        "error": "not_found",
        "message": "세션 로그인이 꺼져 있다",
        "fields": {},
    }


@pytest.mark.parametrize("asynchronous", [False, True], ids=["wsgi", "asgi"])
@pytest.mark.parametrize(("url", "allow"), [("/t/items/", "POST, GET"), ("/t/aitems/", "POST")])
def test_a_wrong_method_is_405_with_allow_and_no_body(
    url: str, allow: str, asynchronous: bool
) -> None:
    response = _send("put", url, asynchronous=asynchronous)
    assert (response.status_code, response["Allow"], response.content) == (405, allow, b"")


@pytest.mark.parametrize(
    ("body", "message", "fields"),
    [
        ("", None, {"name": ["required"]}),  # 빈 본문 = {}
        ("{}", None, {"name": ["required"]}),
        ('{"name": "x", "nope": 1}', None, {"nope": ["not_allowed"]}),
        ('{"name": "x", "qty": "1"}', None, {"qty": ["invalid"]}),  # 문자열을 수로 받지 않는다
        ('{"name": "x", "kind": "z"}', "고를 수 없는 값", {"kind": ["invalid_choice"]}),
        ("[]", "JSON 객체가 필요하다", {}),
        ("null", "JSON 객체가 필요하다", {}),
        ('"a"', "JSON 객체가 필요하다", {}),
        ("{", "JSON 본문이 필요하다", {}),
    ],
)
def test_bad_bodies_are_400_error_not_422(
    body: str, message: str | None, fields: dict[str, list[str]]
) -> None:
    response = _post("/t/items/", body)
    assert response.status_code == 400
    payload = json.loads(response.content)
    assert (payload["error"], payload["fields"]) == ("invalid_args", fields)
    assert payload["message"] == (message or "요청 본문이 틀렸다")


def test_permission_comes_before_body_validation() -> None:
    for body in ("{", '{"qty": "x"}'):
        response = _post("/t/items/", body, who="nobody")
        assert response.status_code == 401
        assert json.loads(response.content)["error"] == "unauthenticated"


@pytest.mark.parametrize(
    ("query", "key"), [("zzz=1", "zzz"), ("page=1&page=2", "page")], ids=["unknown", "repeated"]
)
def test_unknown_and_repeated_query_keys_are_invalid_filter(query: str, key: str) -> None:
    response = _send("get", f"/t/items/?{query}")
    assert response.status_code == 400
    payload = json.loads(response.content)
    assert (payload["error"], payload["fields"]) == ("invalid_filter", {key: ["invalid_filter"]})


def test_query_strings_are_not_strict_and_unset_response_keys_are_left_out() -> None:
    assert json.loads(_send("get", "/t/items/?page=2").content) == {"name": "2", "note": None}
    assert json.loads(_post("/t/items/", '{"name": "x"}').content) == {"name": "x"}


def test_django_and_configuration_errors_use_the_error_format() -> None:
    denied = _send("get", "/t/broken/denied/")
    assert (denied.status_code, json.loads(denied.content)["error"]) == (403, "forbidden")
    model = _send("get", "/t/broken/model/")
    assert json.loads(model.content)["fields"] == {"name": ["taken"]}
    config = _send("get", "/t/broken/config/")
    assert (config.status_code, json.loads(config.content)["error"]) == (500, "internal_error")


def test_a_response_the_schema_does_not_declare_fails_loudly() -> None:
    with pytest.raises(Exception, match="extra"):
        _send("get", "/t/broken/extra/")


def test_app_routes_keep_their_own_error_handling() -> None:
    invalid = _send("post", "/app/", data="{}", content_type="application/json")
    assert (invalid.status_code, "detail" in json.loads(invalid.content)) == (422, True)
    assert _send("get", "/app-error/").status_code == 418


@pytest.mark.parametrize("prefix", ["/", "/o/v2/"])
def test_the_same_router_on_two_apis_keeps_the_kit_behaviour(prefix: str) -> None:
    with override_settings(ROOT_URLCONF=_TWO):
        assert _send("post", f"{prefix}t/items/", csrf=True).status_code == 403
        assert _send("get", f"{prefix}gated/").status_code == 404
        assert _send("put", f"{prefix}t/items/")["Allow"] == "POST, GET"
        bad = _post(f"{prefix}t/items/", "[]")
        assert json.loads(bad.content)["error"] == "invalid_args"
        func = resolve(f"{prefix}t/stream/").func
        assert "default" in func._non_atomic_requests  # type: ignore[attr-defined]


def test_only_marked_paths_are_non_atomic() -> None:
    assert "default" in resolve("/t/stream/").func._non_atomic_requests  # type: ignore[attr-defined]
    assert not getattr(resolve("/t/items/").func, "_non_atomic_requests", None)


@pytest.mark.django_db
def test_atomic_requests_still_roll_back_before_the_error_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(connections["default"].settings_dict, "ATOMIC_REQUESTS", True)
    with override_settings(MIDDLEWARE=["sandcorp_kit.core.middleware.TenantMiddleware"]):
        response = _send("post", "/t/atomic/")
    assert (response.status_code, json.loads(response.content)["error"]) == (404, "not_found")
    assert not Tenant.objects.filter(slug="rolled-back").exists()


@pytest.mark.parametrize("missing", ["auth", "throttle", "response", "operation_id", "url_name"])
def test_an_operation_must_state_what_an_app_could_otherwise_change(missing: str) -> None:
    given: dict[str, Any] = {**_OPEN, "operation_id": "x", "url_name": "kit-x"}
    del given[missing]
    routes = kit_router("x")
    routes.get("x/", **given)(lambda request: None)
    with pytest.raises(KitConfigError, match=missing):
        seal(routes)


def test_the_system_check_finds_an_api_without_install() -> None:
    assert check_ninja_install() == []
    forgot = NinjaAPI(urls_namespace="kt-forgot", docs_url=None)
    forgot.add_router("gated/", _gated())
    with override_settings(ROOT_URLCONF=_urlconf("kit_api_forgot", [path("x/", forgot.urls)])):
        (found,) = check_ninja_install()
    assert found.id == "kit_core.E191"
    assert "kt-forgot" in found.msg


def test_kit_reverse_round_trips_through_a_single_namespace() -> None:
    url = kit_reverse("kit-t-broken", args=["x"])
    assert url == "/t/broken/x/"
    assert resolve(url).view_name == "kt-one:kit-t-broken"
    with pytest.raises(NoReverseMatch):
        kit_reverse("kit-nowhere")
    with pytest.raises(NoReverseMatch):
        kit_reverse("kit-t-items", namespace="kt-two")


def test_kit_reverse_picks_by_request_setting_or_argument_when_mounted_twice() -> None:
    with override_settings(ROOT_URLCONF=_TWO):
        assert kit_namespaces("kit-t-items") == ["kt-one", "outer:kt-two"]
        with pytest.raises(ImproperlyConfigured, match="outer:kt-two"):
            kit_reverse("kit-t-items")
        for namespace, url in (("kt-one", "/t/items/"), ("outer:kt-two", "/o/v2/t/items/")):
            assert kit_reverse("kit-t-items", namespace=namespace) == url
            assert resolve(url).namespace == namespace
        request = HttpRequest()
        request.resolver_match = resolve("/o/v2/t/stream/")
        assert kit_reverse("kit-t-items", request=request) == "/o/v2/t/items/"
        with override_settings(SANDCORP_KIT={"URL_NAMESPACE": "kt-one"}):
            assert kit_reverse("kit-t-items") == "/t/items/"
            assert kit_reverse("kit-t-items", request=request) == "/o/v2/t/items/"
