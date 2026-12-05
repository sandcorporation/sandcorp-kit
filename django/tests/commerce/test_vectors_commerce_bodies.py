"""벡터 `commerce/request-bodies` — HTTP 본문이 서비스에 넘어가는 값 또는 오류 칸. DB 없음.

서비스의 검사는 실제로 돌고, DB 에 닿는 첫 자리만 `_Reached` 로 끊는다.
"""

import inspect
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, NoReturn

import pytest
from django.test import Client, override_settings
from django.urls import path
from ninja import NinjaAPI

from sandcorp_kit.commerce import cart, catalog, stock
from sandcorp_kit.commerce.http import router
from sandcorp_kit.core.api import install
from sandcorp_kit.core.principal import Principal

_VECTOR = json.loads(
    (Path(__file__).resolve().parents[3] / "spec/vectors/commerce/request-bodies.json").read_text(
        encoding="utf-8"
    )
)
_WHO = Principal(
    iss="kit:session",
    sub="1",
    kind="user",
    via="web",
    tenant_id="1",
    scopes=frozenset({"commerce.product", "commerce.order", "commerce.stock"}),
)
_URLS = ModuleType("kit_commerce_bodies_urls")
_API = NinjaAPI(urls_namespace="kt-commerce-bodies", docs_url=None)
install(_API)
_API.add_router("kit/commerce/", router(lambda request: _WHO))
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]

# op → (길, 서비스 모듈, 견줄 인자, DB 에 닿는 첫 자리 — None 이면 서비스 자체)
_OPS: dict[str, tuple[str, ModuleType, tuple[str, ...], str | None]] = {
    "create_product": (
        "products",
        catalog,
        ("name", "description", "cost", "axes", "price", "stock"),
        "transaction.atomic",
    ),
    "create_sku": ("products/p/skus", catalog, ("values", "price", "stock"), "_load"),
    "set_sku_active": ("skus/s/active", catalog, ("active",), None),
    "adjust_stock": (
        "skus/s/stock",
        stock,
        ("delta", "reason", "restock", "dedupe_key"),
        "retrying",
    ),
    "add_item": ("cart/items", cart, ("sku_id", "quantity"), "get_scoped"),
    "set_quantity": ("cart/items/s", cart, ("quantity",), "_line"),
}
_RENAMED = {"sku_id": "sku"}


class _Reached(Exception):
    """서비스 검사를 다 지나 DB 에 닿았다."""


def _stop(*args: object, **kwargs: object) -> NoReturn:
    raise _Reached


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


def _recording(
    service: Callable[..., Any],
    names: tuple[str, ...],
    then: Callable[..., Any],
    into: dict[str, object],
) -> Callable[..., Any]:
    def call(*args: object, **kwargs: object) -> object:
        bound = inspect.signature(service).bind(*args, **kwargs)
        bound.apply_defaults()
        into.update({_RENAMED.get(n, n): bound.arguments[n] for n in names})
        return then(*args, **kwargs)

    return call


@pytest.mark.parametrize("case", _VECTOR["cases"], ids=[c["name"] for c in _VECTOR["cases"]])
def test_request_body(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    assert set(case) == {"name", "op", "body", "expect"}
    url, module, names, boundary = _OPS[case["op"]]
    service = getattr(module, case["op"])
    seen: dict[str, object] = {}
    then = service
    if boundary is None:
        then = _stop
    elif boundary == "transaction.atomic":
        monkeypatch.setattr(module.transaction, "atomic", _stop)
    else:
        monkeypatch.setattr(module, boundary, _stop)
    monkeypatch.setattr(module, case["op"], _recording(service, names, then, seen))
    body = case["body"] if isinstance(case["body"], str) else json.dumps(case["body"])
    found: dict[str, object]
    try:
        response = Client().post(f"/kit/commerce/{url}", body, content_type="application/json")
    except _Reached:
        found = {"call": seen}
    else:
        assert response.status_code == 400, response.content
        found = {"error": response.json()["error"], "fields": response.json().get("fields", {})}
    # `True == 1` 이라 JSON 글자로 견준다.
    assert json.dumps(found, sort_keys=True) == json.dumps(case["expect"], sort_keys=True)
