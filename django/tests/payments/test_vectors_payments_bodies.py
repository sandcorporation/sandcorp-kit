"""벡터 `payments/request-bodies` — HTTP 본문이 서비스에 넘어가는 값 또는 오류 칸. DB 없음."""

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

from sandcorp_kit.core.api import install
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.payments import service, settlement
from sandcorp_kit.payments.http import router

_VECTOR = json.loads(
    (Path(__file__).resolve().parents[3] / "spec/vectors/payments/request-bodies.json").read_text(
        encoding="utf-8"
    )
)
_WHO = Principal(
    iss="kit:session",
    sub="1",
    kind="user",
    via="web",
    tenant_id="1",
    scopes=frozenset({"payments.pay", "payments.settle"}),
)
_URLS = ModuleType("kit_payments_bodies_urls")
_API = NinjaAPI(urls_namespace="kt-payments-bodies", docs_url=None)
install(_API)
_API.add_router("kit/payments/", router(lambda request: _WHO))
_URLS.urlpatterns = [path("", _API.urls)]  # type: ignore[attr-defined]

# op → (길, 서비스 모듈, 견줄 인자). 검사는 서비스에 닿기 전에 끝난다.
_OPS: dict[str, tuple[str, ModuleType, tuple[str, ...]]] = {
    "prepare": ("prepare", service, ("order_ref", "gateway")),
    "complete": ("payments/p/complete", service, ("client_result",)),
    "confirm_manual": ("payments/p/confirm", service, ("payment_token",)),
    "adjust": (
        "settlements/s/adjustments",
        settlement,
        ("target", "note", "gross", "refunded", "fee"),
    ),
}


class _Reached(Exception):
    """본문 검사를 지나 서비스를 불렀다."""


@pytest.fixture(autouse=True)
def _mounted() -> Iterator[None]:
    with override_settings(ROOT_URLCONF=_URLS, MIDDLEWARE=[], SANDCORP_KIT={}):
        yield


def _recording(
    service_function: Callable[..., Any], names: tuple[str, ...], into: dict[str, object]
) -> Callable[..., NoReturn]:
    def call(*args: object, **kwargs: object) -> NoReturn:
        bound = inspect.signature(service_function).bind(*args, **kwargs)
        bound.apply_defaults()
        into.update({n: bound.arguments[n] for n in names})
        raise _Reached

    return call


@pytest.mark.parametrize("case", _VECTOR["cases"], ids=[c["name"] for c in _VECTOR["cases"]])
def test_request_body(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    assert set(case) == {"name", "op", "body", "expect"}
    url, module, names = _OPS[case["op"]]
    seen: dict[str, object] = {}
    monkeypatch.setattr(module, case["op"], _recording(getattr(module, case["op"]), names, seen))
    body = case["body"] if isinstance(case["body"], str) else json.dumps(case["body"])
    found: dict[str, object]
    try:
        response = Client().post(f"/kit/payments/{url}", body, content_type="application/json")
    except _Reached:
        found = {"call": seen}
    else:
        assert response.status_code == 400, response.content
        found = {"error": response.json()["error"], "fields": response.json().get("fields", {})}
    # `True == 1` 이라 JSON 글자로 견준다.
    assert json.dumps(found, sort_keys=True) == json.dumps(case["expect"], sort_keys=True)
