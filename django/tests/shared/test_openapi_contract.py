"""`spec/openapi/*.yaml` 과 데모 `NinjaAPI` 가 만든 스키마를 양방향으로 대조한다. DB 없음.

견주는 것: 경로·메서드·상태 코드·media type, 요청·응답의 칸 이름과 required(타입은 보지 않는다),
query·path·header 인자의 (자리, 이름, required). `demo` 태그와 `HEAD` 는 뺀다.
"""

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from config.urls import api
from django.test import Client, override_settings

SPEC = Path(__file__).resolve().parents[3] / "spec" / "openapi"
METHODS = ("get", "post", "put", "patch", "delete")
UNSAFE = ("POST", "PUT", "PATCH", "DELETE")

# 아직 ninja 로 옮기지 않은 연산. 모듈 티켓이 자기 것만 지운다(다 옮기면 목록째 지운다).
PENDING = frozenset(
    {
        # ai.yaml
        "GET /kit/ai/runs",
        "GET /kit/ai/budget",
        "GET /kit/ai/proposals",
        "POST /kit/ai/proposals/{id}/approve",
        "POST /kit/ai/proposals/{id}/reject",
        "GET /kit/ai/rules",
        "PATCH /kit/ai/rules/{id}",
        "GET /kit/ai/rules/{id}/runs",
        "GET /kit/ai/connections",
        # auth.yaml
        "GET /kit/auth/csrf/",
        "POST /kit/auth/login/",
        "POST /kit/auth/login/totp/",
        "POST /kit/auth/logout/",
        "GET /kit/auth/session/",
        "POST /kit/auth/reauth/",
        "POST /kit/auth/password/",
        "POST /kit/auth/password/reset/",
        "POST /kit/auth/password/reset/confirm/",
        "POST /kit/auth/totp/",
        "DELETE /kit/auth/totp/",
        "POST /kit/auth/totp/confirm/",
        "GET /kit/auth/social/{provider}/start/",
        "GET /kit/auth/social/{provider}/callback/",
        "GET /kit/auth/social/identities/",
        "DELETE /kit/auth/social/identities/{id}/",
        "GET /.well-known/oauth-protected-resource/{path}",
        "GET /oauth/authorize",
        "POST /oauth/authorize",
        "POST /oauth/token",
        "POST /oauth/revoke",
        "GET /oauth/userinfo",
        "GET /oauth/jwks.json",
        "GET /oauth/consents",
        "POST /oauth/consents/{id}/revoke",
        "GET /.well-known/oauth-authorization-server",
        # commerce.yaml
        "GET /kit/commerce/products",
        "POST /kit/commerce/products",
        "GET /kit/commerce/products/{product_id}",
        "POST /kit/commerce/products/{product_id}/archive",
        "POST /kit/commerce/products/{product_id}/restore",
        "POST /kit/commerce/products/{product_id}/skus",
        "POST /kit/commerce/skus/{sku_id}/active",
        "POST /kit/commerce/skus/{sku_id}/stock",
        "GET /kit/commerce/stock-movements",
        "GET /kit/commerce/cart",
        "DELETE /kit/commerce/cart",
        "POST /kit/commerce/cart/items",
        "POST /kit/commerce/cart/items/{sku_id}",
        "DELETE /kit/commerce/cart/items/{sku_id}",
        "POST /kit/commerce/cart/checkout",
        "GET /kit/commerce/orders",
        "GET /kit/commerce/orders/{order_id}",
        "POST /kit/commerce/orders/{order_id}/cancel",
        "POST /kit/commerce/orders/{order_id}/fulfill",
        # core.yaml
        "GET /healthz",
        "GET /readyz",
        # documents.yaml
        "POST /kit/documents/documents",
        "GET /kit/documents/documents",
        "GET /kit/documents/documents/{id}",
        "GET /kit/documents/documents/{id}/download",
        "POST /kit/documents/documents/{id}/retry",
        "POST /kit/documents/documents/{id}/void",
        "POST /kit/documents/documents/{id}/sign-requests",
        "GET /kit/documents/documents/{id}/sign-requests",
        "GET /kit/documents/sign-requests/{id}",
        "GET /kit/documents/sign-requests/{id}/completed",
        "GET /kit/documents/sign/{token}",
        "POST /kit/documents/sign/{token}/code",
        "POST /kit/documents/sign/{token}/verify",
        "GET /kit/documents/sign/{token}/document",
        "POST /kit/documents/sign/{token}/sign",
        "POST /kit/documents/sign/{token}/decline",
        "GET /kit/documents/sign/{token}/page",
        "GET /kit/documents/completed/{token}",
        # inquiry.yaml
        "POST /kit/inquiry/submit/",
        "GET /kit/inquiry/",
        "POST /kit/inquiry/{id}/answer",
        "POST /kit/inquiry/{id}/close",
        "POST /kit/inquiry/{id}/reply",
        # mcp.yaml
        "POST /mcp",
        "GET /mcp",
        "DELETE /mcp",
        # notify.yaml
        "POST /kit/notify/webhooks/solapi/{endpoint_id}/",
        # payments.yaml
        "POST /kit/payments/prepare",
        "POST /kit/payments/payments/{id}/complete",
        "POST /kit/payments/payments/{id}/confirm",
        "GET /kit/payments/payments/{id}",
        "GET /kit/payments/settlements",
        "GET /kit/payments/settlements/{id}",
        "POST /kit/payments/settlements/{id}/close",
        "POST /kit/payments/settlements/{id}/adjustments",
        "POST /kit/payments/webhooks/{gateway}/{token}/",
        # perm.yaml
        "GET /kit/perm/me/",
        "GET /kit/perm/roles/",
        "POST /kit/perm/roles/",
        "PATCH /kit/perm/roles/{key}/",
        "PUT /kit/perm/members/{membership_id}/roles/{key}/",
        "DELETE /kit/perm/members/{membership_id}/roles/{key}/",
        "POST /kit/perm/members/{membership_id}/disable/",
        # privacy.yaml
        "GET /kit/privacy/access-log",
        "GET /kit/privacy/access-review",
        # sheets.yaml
        "POST /kit/sheets/specs/{key}/imports",
        "GET /kit/sheets/imports/{id}",
        "POST /kit/sheets/imports/{id}/commit",
        "GET /kit/sheets/imports/{id}/errors.xlsx",
        # storage.yaml
        "POST /kit/storage/uploads",
        "POST /kit/storage/files/{id}/complete",
        "GET /kit/storage/files/{id}",
        "DELETE /kit/storage/files/{id}",
        "GET /kit/storage/files/{id}/download",
        "GET /kit/storage/o/{key}",
        "PUT /kit/storage/o/{key}",
        # usage.yaml
        "GET /kit/usage/summary",
        "GET /kit/usage/limits",
        "GET /kit/usage/metrics",
        "PUT /kit/usage/limits/{rule_key}",
    }
)

# 스키마 비교만 건너뛰는 칸: (「메서드 경로」, 단위) → 까닭. 단위는 요청의 "query"·"body" 또는
# 응답의 "상태 media". 상태 코드·media type 의 있고 없음은 늘 본다.
EXCEPTIONS: dict[tuple[str, str], str] = {}

# CSRF 를 걸지 않는 unsafe 연산(「메서드 경로」) → 까닭.
CSRF_EXEMPT: dict[str, str] = {}

# 칸 모양: 잎은 None, 객체는 {칸: (required, 모양)}, 배열은 ("[]", 모양), 자유 키 객체는
# ("{}", 모양), 서로 다른 갈래는 ("|", 갈래들).
Shape = Any


def _resolve(node: Any, document: Mapping[str, Any]) -> Any:
    while isinstance(node, dict) and "$ref" in node:
        file, _, pointer = node["$ref"].partition("#")
        if file:
            document = yaml.safe_load((SPEC / file).read_text(encoding="utf-8"))
        target: Any = document
        for key in pointer.strip("/").split("/"):
            target = target[key]
        node = target
    return node


def _flatten(schema: Any, document: Mapping[str, Any]) -> dict[str, Any]:
    """`$ref` 를 풀고 `allOf` 를 합친 한 겹."""
    node = dict(_resolve(schema, document) or {})
    for part in node.pop("allOf", []):
        inner = _flatten(part, document)
        properties = {**node.get("properties", {}), **inner.pop("properties", {})}
        required = [*node.get("required", []), *inner.pop("required", [])]
        node = {**inner, **node, "properties": properties, "required": required}
    return node


def shape(schema: Any, document: Mapping[str, Any], depth: int = 0) -> Shape:
    if depth > 12:  # 자기를 가리키는 Schema
        return None
    node = _flatten(schema, document)
    branches = node.get("oneOf") or node.get("anyOf")
    if branches:
        # `null` 갈래는 잎이다 — `type: [x, "null"]` 과 같아진다.
        found = {repr(s): s for b in branches if (s := shape(b, document, depth + 1)) is not None}
        if len(found) <= 1:
            return next(iter(found.values()), None)
        return ("|", tuple(found[key] for key in sorted(found)))
    if node.get("properties"):
        required = set(node.get("required", []))
        return {
            name: (name in required, shape(child, document, depth + 1))
            for name, child in sorted(node["properties"].items())
        }
    for key, mark in (("items", "[]"), ("additionalProperties", "{}")):
        if isinstance(node.get(key), dict):
            inner = shape(node[key], document, depth + 1)
            return None if inner is None else (mark, inner)
    return None


def _content(node: Any, document: Mapping[str, Any]) -> dict[str, Shape]:
    return {
        media: shape(found.get("schema"), document)
        for media, found in (node.get("content") or {}).items()
    }


def operation(
    path: str, op: Mapping[str, Any], shared: list[Any], document: Mapping[str, Any]
) -> dict[str, Any]:
    """견줄 모양 하나. 경로 인자 이름은 자리 순서로 바꾼다."""
    places = re.findall(r"\{([^}]*)\}", path)
    params = set()
    for raw in [*shared, *op.get("parameters", [])]:
        found = _resolve(raw, document)
        name = found["name"]
        if found["in"] == "path":
            name = str(places.index(name))
        elif found["in"] == "header":
            name = name.lower()
        params.add((found["in"], name, bool(found.get("required", False))))
    body = _resolve(op.get("requestBody") or {}, document)
    return {
        "params": params,
        "request": _content(body, document),
        "responses": {
            str(status): _content(_resolve(found, document), document)
            for status, found in op["responses"].items()
        },
    }


def skip_excepted(found: dict[str, Any], units: set[str]) -> dict[str, Any]:
    """예외 단위의 스키마만 지운다 — 상태 코드와 media type 은 남는다."""
    return {
        "params": {p for p in found["params"] if not ("query" in units and p[0] == "query")},
        "request": {
            media: None if "body" in units else value for media, value in found["request"].items()
        },
        "responses": {
            status: {
                media: None if f"{status} {media}" in units else value
                for media, value in content.items()
            }
            for status, content in found["responses"].items()
        },
    }


def _key(method: str, path: str) -> tuple[str, str]:
    return method, re.sub(r"\{[^}]*\}", "{}", path)


def operations(documents: list[Mapping[str, Any]]) -> dict[tuple[str, str], tuple[str, Any]]:
    """(메서드, 이름 뺀 경로) → (「메서드 경로」, 견줄 모양)."""
    found: dict[tuple[str, str], tuple[str, Any]] = {}
    for document in documents:
        for path, item in document["paths"].items():
            for method, op in item.items():
                if method not in METHODS or "demo" in op.get("tags", []):
                    continue
                key = _key(method.upper(), path)
                assert key not in found, f"두 번 적힌 연산: {method.upper()} {path}"
                found[key] = (
                    f"{method.upper()} {path}",
                    operation(path, op, item.get("parameters", []), document),
                )
    return found


@pytest.fixture(scope="module")
def written() -> dict[tuple[str, str], tuple[str, Any]]:
    return operations(
        [yaml.safe_load(f.read_text(encoding="utf-8")) for f in sorted(SPEC.glob("*.yaml"))]
    )


@pytest.fixture(scope="module")
def generated() -> dict[tuple[str, str], tuple[str, Any]]:
    schema = json.loads(json.dumps(api.get_openapi_schema(path_prefix="")))
    return operations([schema])


def test_pending_operations_are_still_written_and_not_yet_generated(
    written: dict[tuple[str, str], tuple[str, Any]],
    generated: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    names = {name for name, _ in written.values()}
    assert sorted(PENDING - names) == [], "yaml 에 없는 PENDING"
    done = [name for key, (name, _) in written.items() if name in PENDING and key in generated]
    assert done == [], "옮긴 연산은 PENDING 에서 지운다"


def test_written_and_generated_operations_are_the_same_set(
    written: dict[tuple[str, str], tuple[str, Any]],
    generated: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    expected = {key for key, (name, _) in written.items() if name not in PENDING}
    assert sorted(expected - set(generated)) == [], "yaml 에 있는데 코드에 없다"
    assert sorted(set(generated) - expected) == [], "코드에 있는데 yaml 에 없다"


def test_written_and_generated_shapes_match(
    written: dict[tuple[str, str], tuple[str, Any]],
    generated: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    differences = []
    for key, (_, made) in generated.items():
        name, spec = written[key]
        units = {unit for excepted, unit in EXCEPTIONS if excepted == name}
        wanted, got = skip_excepted(spec, units), skip_excepted(made, units)
        differences += [
            f"{name} {part}:\n  yaml {wanted[part]}\n  코드 {got[part]}"
            for part in wanted
            if wanted[part] != got[part]
        ]
    assert not differences, "\n".join(differences)


def test_every_exception_names_a_unit_that_exists(
    written: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    by_name = dict(written.values())
    for name, unit in EXCEPTIONS:
        found = by_name[name]
        units = {"query", "body"} | {
            f"{status} {media}"
            for status, content in found["responses"].items()
            for media in content
        }
        assert unit in units, (name, unit)


@override_settings(MIDDLEWARE=[])
def test_every_unsafe_operation_refuses_a_request_without_a_csrf_token(
    generated: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    client = Client(enforce_csrf_checks=True)
    passed = []
    for (method, _path), (name, _shape_of) in generated.items():
        if method not in UNSAFE or name in CSRF_EXEMPT:
            continue
        url = re.sub(r"\{[^}]*\}", "1", name.split(" ", 1)[1])
        response = client.generic(method, url)
        if response.status_code != 403 or b"CSRF" not in response.content:
            passed.append(name)
    assert passed == []


_DOC: dict[str, Any] = {
    "components": {
        "schemas": {
            "Item": {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "string"}, "note": {"type": ["string", "null"]}},
            }
        }
    }
}


def _shape(schema: Any) -> Shape:
    return shape(schema, _DOC)


def test_normalising_ignores_how_the_same_shape_is_written() -> None:
    item = {"id": (True, None), "note": (False, None)}
    ref = {"$ref": "#/components/schemas/Item"}
    assert _shape(ref) == item
    assert _shape({"allOf": [ref], "default": {}}) == item
    assert _shape({"anyOf": [ref, {"type": "null"}]}) == item
    assert _shape({"allOf": [ref, {"properties": {"x": {}}, "required": ["x"]}]}) == {
        **item,
        "x": (True, None),
    }
    other = {"type": "object", "properties": {"n": {}}}
    assert _shape({"oneOf": [ref, other]}) == _shape({"anyOf": [other, ref]})
    assert _shape({"type": "array", "items": ref}) == ("[]", item)
    assert _shape({"type": "object", "additionalProperties": ref}) == ("{}", item)
    assert _shape({"type": "object", "additionalProperties": {"type": "array"}}) is None


def test_normalising_keeps_names_required_and_places() -> None:
    assert _shape({"properties": {"id": {}}}) != _shape(
        {"properties": {"id": {}}, "required": ["id"]}
    )
    written = operation(
        "/a/{type}/{id}/",
        {
            "parameters": [
                {"in": "path", "name": "id", "required": True},
                {"in": "header", "name": "X-Tenant"},
            ],
            "requestBody": {"required": True, "content": {"application/json": {}}},
            "responses": {200: {"description": ""}},
        },
        [],
        _DOC,
    )
    made = operation(
        "/a/{target_type}/{target_id}/",
        {
            "parameters": [
                {"in": "path", "name": "target_id", "required": True},
                {"in": "header", "name": "x-tenant", "required": False},
            ],
            "requestBody": {"content": {"application/json": {}}},
            "responses": {"200": {"description": "OK"}},
        },
        [],
        _DOC,
    )
    assert written == made
    assert ("path", "1", True) in written["params"]


def test_an_exception_skips_only_the_schema_of_its_unit() -> None:
    found = {
        "params": {("query", "q", False), ("path", "0", True)},
        "request": {"application/json": {"a": (True, None)}},
        "responses": {
            "200": {"application/json": {"a": (True, None)}},
            "400": {"application/json": {"e": (True, None)}},
        },
    }
    skipped = skip_excepted(found, {"query", "200 application/json"})
    assert skipped["params"] == {("path", "0", True)}
    assert skipped["request"] == found["request"]
    assert skipped["responses"] == {
        "200": {"application/json": None},
        "400": {"application/json": {"e": (True, None)}},
    }
