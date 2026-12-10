"""`spec/openapi/*.yaml` 과 데모 `NinjaAPI` 가 만든 스키마를 양방향으로 대조한다. DB 없음.

견주는 것: 경로·메서드·상태 코드·media type, 요청·응답의 칸 이름과 required(타입은 보지 않는다),
query·path·header 인자의 (자리, 이름, required). `demo` 태그와 `HEAD` 는 뺀다. 건너뛰는 것은 그
밖에 `EXCEPTIONS` 의 칸뿐이다. CSRF 훑기와 모듈 대조는 문서에 숨긴 길까지 URL 에서 뽑는다.
"""

import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from config.urls import api
from django.test import Client, override_settings
from django.urls import URLPattern, URLResolver, get_resolver
from ninja.operation import Operation

import sandcorp_kit
from sandcorp_kit.core.apimarks import KIT_PATH_VIEW

SPEC = Path(__file__).resolve().parents[3] / "spec" / "openapi"
METHODS = ("get", "post", "put", "patch", "delete")
UNSAFE = ("POST", "PUT", "PATCH", "DELETE")

# 스키마 비교만 건너뛰는 칸: (「메서드 경로」, 단위) → 까닭. 단위는 요청의 "query"·"body" 또는
# 응답의 "상태 media". 상태 코드·media type 의 있고 없음은 늘 본다.
EXCEPTIONS: dict[tuple[str, str], str] = {
    ("GET /kit/usage/summary", "query"): "동적 목록 규약 문법(서비스 파서)",
    ("GET /kit/inquiry/", "query"): "동적 목록 규약 문법(서비스 파서)",
    ("GET /kit/usage/metrics", "200 text/plain"): "Prometheus 텍스트",
    ("GET /kit/commerce/products", "query"): "동적 목록 규약 문법(서비스 파서)",
    ("GET /kit/commerce/stock-movements", "query"): "동적 목록 규약 문법(서비스 파서)",
    ("GET /kit/commerce/orders", "query"): "동적 목록 규약 문법(서비스 파서)",
    (
        "GET /kit/auth/social/{provider}/callback/",
        "query",
    ): "제공자가 보낸 값 전체를 어댑터에 넘긴다",
    ("GET /kit/mailbox/oauth/callback/", "query"): "공급자가 보낸 값 전체를 서비스에 넘긴다",
    ("GET /kit/documents/sign/{token}/document", "200 application/pdf"): "PDF 바이트",
    ("GET /kit/documents/completed/{token}", "200 application/pdf"): "PDF 바이트",
    ("GET /kit/documents/sign/{token}/page", "200 text/html"): "HTML + CSP",
    ("GET /kit/storage/o/{key}", "query"): "서명 값 — 질의 전체를 서명 검증에 넣는다",
    ("PUT /kit/storage/o/{key}", "query"): "서명 값 — 질의 전체를 서명 검증에 넣는다",
    ("PUT /kit/storage/o/{key}", "body"): "파일 바이트를 조각으로 흘려 저장한다",
    ("GET /kit/storage/o/{key}", "200 application/octet-stream"): "파일 스트리밍",
    (
        "GET /kit/sheets/imports/{id}/errors.xlsx",
        "200 application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ): "xlsx 파일",
    **{
        (f"POST /{route}", "body"): "JSON-RPC — 크기·판·Bearer 를 본문 해석보다 먼저 본다"
        for route in ("mcp", "mcp/async")
    },
    **{
        (f"POST /{route}", "200 application/json"): "JSON-RPC 답(배치면 배열)"
        for route in ("mcp", "mcp/async")
    },
    ("GET /oauth/authorize", "query"): "authlib 이 질의를 읽는다",
    ("GET /oauth/authorize", "200 text/html"): "동의 화면",
    ("POST /oauth/authorize", "200 text/html"): "동의 화면",
    ("POST /oauth/authorize", "body"): "authlib 이 폼을 읽는다",
    **{
        (f"POST /oauth/{name}", unit): "authlib 이 폼·클라이언트 인증을 읽고 본문·머리를 만든다"
        for name in ("token", "revoke")
        for unit in ("body", "200 application/json", "400 application/json", "401 application/json")
    },
    ("POST /kit/notify/webhooks/solapi/{endpoint_id}/", "body"): "원본 바이트로 HMAC 을 검증한다",
    ("POST /kit/slack/interactivity/", "body"): "원본 바이트로 HMAC 을 검증한다",
    ("POST /kit/slack/events/", "body"): "원본 바이트로 HMAC 을 검증한다",
    (
        "POST /kit/payments/webhooks/{gateway}/{token}/",
        "body",
    ): "서명 검증에 원본 바이트가 필요하다",
}

# CSRF 를 걸지 않는 unsafe 연산(「메서드 경로」) → 까닭.
CSRF_EXEMPT: dict[str, str] = (
    {
        f"POST /kit/documents/sign/{{token}}/{step}": "서명자 길 — 로그인·쿠키 없이 토큰이 입장권"
        for step in ("code", "verify", "sign", "decline")
    }
    | {
        "POST /kit/inquiry/submit/": "익명 접수 — 세션 쿠키가 있을 때만 `auth=` 가 CSRF 검사",
    }
    | {"PUT /kit/storage/o/{key}": "서명 주소 — 세션·토큰 없이 서명이 입장권"}
    | {
        f"{method} /{route}": "Bearer 만 받는다(쿠키를 보지 않는다)"
        for method in ("POST", "DELETE")
        for route in ("mcp", "mcp/async")
    }
    | {
        f"POST /oauth/{name}": "클라이언트 인증 — 쿠키를 보지 않는다"
        for name in ("token", "revoke")
    }
    | {"POST /oauth/userinfo": "Bearer 만 받는다(쿠키를 보지 않는다)"}
    | {
        "POST /kit/notify/webhooks/solapi/{endpoint_id}/": "대행사 웹훅 — 서명이 인증",
        "POST /kit/payments/webhooks/{gateway}/{token}/": "PG 웹훅 — 주소 토큰·서명이 인증",
        "POST /kit/slack/interactivity/": "Slack 단추 — 서명이 인증",
        "POST /kit/slack/events/": "Slack 이벤트 — 서명이 인증",
    }
)

# 칸 모양: 잎은 None, 객체는 {칸: (required, 모양)}(칸 없는 객체는 {}), 배열은 ("[]", 모양),
# 자유 키 객체는 ("{}", 모양), 서로 다른 갈래는 ("|", 갈래들).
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
        merged = {**inner, **node}
        if "properties" in node or "properties" in inner:
            merged["properties"] = {**node.get("properties", {}), **inner.get("properties", {})}
        merged["required"] = [*node.get("required", []), *inner.get("required", [])]
        node = merged
    return node


def shape(schema: Any, document: Mapping[str, Any], depth: int = 0) -> Shape:
    if depth > 12:  # 자기를 가리키는 Schema
        return None
    node = _flatten(schema, document)
    branches = node.get("oneOf") or node.get("anyOf")
    if branches:
        # `null` 갈래만 버린다 — `type: [x, "null"]` 과 같아진다. 빈 객체·잎 갈래는 남고,
        # union 옆의 properties·required 는 갈래마다 더한다.
        common = {key: node[key] for key in ("properties", "required") if key in node}
        found: dict[str, Shape] = {}
        for branch in branches:
            if _flatten(branch, document).get("type") != "null":
                inner = shape({"allOf": [branch, common]}, document, depth + 1)
                found[repr(inner)] = inner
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
    return {} if "properties" in node else None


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


def test_written_and_generated_operations_are_the_same_set(
    written: dict[tuple[str, str], tuple[str, Any]],
    generated: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    assert sorted(set(written) - set(generated)) == [], "yaml 에 있는데 코드에 없다"
    assert sorted(set(generated) - set(written)) == [], "코드에 있는데 yaml 에 없다"


def test_generated_operation_ids_are_unique() -> None:
    ids = Counter(
        op["operationId"]
        for item in api.get_openapi_schema(path_prefix="")["paths"].values()
        for op in item.values()
    )
    assert {name: count for name, count in ids.items() if count > 1} == {}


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


def _mounted(
    patterns: list[URLPattern | URLResolver], prefix: str = "/"
) -> Iterator[tuple[str, Operation]]:
    """URL 에 실제로 붙은 키트 연산 — 문서에 숨긴 길(`include_in_schema=False`)까지."""
    for pattern in patterns:
        route = prefix + str(pattern.pattern)
        if isinstance(pattern, URLResolver):
            yield from _mounted(pattern.url_patterns, route)
        elif view := pattern.callback.__dict__.get(KIT_PATH_VIEW):
            for found in view.operations:
                yield route, found


@pytest.fixture(scope="module")
def mounted() -> list[tuple[str, Operation]]:
    # 한 길의 `url_pattern` 은 연산 수만큼 겹쳐 나온다.
    found = _mounted(get_resolver("config.urls").url_patterns)
    return list({(route, id(op)): (route, op) for route, op in found}.values())


def test_every_module_with_an_http_layer_is_mounted_in_the_demo_api(
    mounted: list[tuple[str, Operation]],
) -> None:
    root = Path(sandcorp_kit.__file__).parent
    layers = {found.parent.name for found in root.glob("*/http.py")}
    assert {op.view_func.__module__.split(".")[1] for _, op in mounted} == layers


@override_settings(ROOT_URLCONF="config.urls", MIDDLEWARE=[])
def test_every_unsafe_operation_refuses_a_request_without_a_csrf_token(
    mounted: list[tuple[str, Operation]],
    generated: dict[tuple[str, str], tuple[str, Any]],
) -> None:
    exempt = {_key(*name.split(" ", 1)) for name in CSRF_EXEMPT}
    client = Client(enforce_csrf_checks=True)
    seen, passed = set(), []
    for route, found in mounted:
        path = re.sub(r"<[^>]*>", "{}", route)
        for method in set(found.methods) & set(UNSAFE):
            keys = {(method, path)}
            if not found.include_in_schema:  # 숨긴 끝 빗금 길은 보이는 길의 면제를 따른다
                keys.add((method, path.rstrip("/")))
            seen |= keys
            if keys & exempt:
                continue
            response = client.generic(method, path.replace("{}", "1"))
            if response.status_code != 403 or b"CSRF" not in response.content:
                passed.append(f"{method} {path}")
    assert passed == []
    # 훑기가 비지 않았다 — `seal` 을 빠뜨린 Router 의 연산은 여기서 드러난다.
    assert {key for key in generated if key[0] in UNSAFE} - seen == set()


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


def test_normalising_keeps_an_empty_object_branch_apart_from_null() -> None:
    item = {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}
    empty = {"type": "object", "properties": {}}
    assert _shape({"anyOf": [item, empty]}) != _shape(item)
    assert _shape({"anyOf": [item, {"type": "string"}]}) != _shape(item)
    assert _shape({"anyOf": [item, {"type": "null"}]}) == _shape(item)
    assert _shape({"allOf": [{"type": "string"}]}) is None


def test_normalising_adds_properties_beside_a_union_to_every_branch() -> None:
    union: dict[str, Any] = {"anyOf": [{"properties": {"a": {}}}, {"properties": {"b": {}}}]}
    common = {"properties": {"must": {}}, "required": ["must"]}
    assert _shape({**common, **union}) != _shape(union)
    assert _shape({**common, **union}) == _shape(
        {"anyOf": [{"allOf": [common, branch]} for branch in union["anyOf"]]}
    )
    nullable = {**common, "anyOf": [{"properties": {"a": {}}}, {"type": "null"}]}
    assert _shape(nullable) == {"a": (False, None), "must": (True, None)}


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
