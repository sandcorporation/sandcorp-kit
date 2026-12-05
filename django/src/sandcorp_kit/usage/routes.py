"""HTTP 경로 표 — `USAGE["HTTP"]["ROUTES"]`(spec/modules/usage.md 「HTTP 미들웨어」).

```python
"HTTP": {"ROUTES": [
    {"prefix": "/api/chat", "call_type": "chat",
     "keys": {"visitor": "header:X-Visitor-Id", "ip": "ip"}},
]}
```

`prefix` 로 시작하는 경로의 요청은 `call_type` 의 `entry=http` 요청 수 규칙을 센다(가장 긴
접두가 이긴다). `keys` 는 `key:<이름>` 범위 규칙이 읽는 키의 출처다: `ip`(신뢰 프록시 규칙으로만
얻은 주소 — 날 `X-Forwarded-For` 는 읽지 않는다)·`user`(`kind:sub`)·`header:<이름>`.
키 값은 한도 키일 뿐이다 — 개수가 큰 값(IP·방문자)은 일 버킷 차원이 아니다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from django.http import HttpRequest

from sandcorp_kit.audit.ip import client_ip
from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.usage.conf import usage_settings
from sandcorp_kit.usage.context import digest, shorten

IP = "ip"
USER = "user"
HEADER_PREFIX = "header:"
_HEADER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_KEY_NAME = re.compile(r"[a-z][a-z0-9_]*")
_ROUTE_FIELDS = frozenset({"prefix", "call_type", "keys"})


@dataclass(frozen=True, slots=True)
class Route:
    prefix: str
    call_type: str
    keys: Mapping[str, str]


def route_problems(raw: object, index: int) -> list[str]:
    """경로 표 항목 하나의 문제 목록 — 시작 점검 `kit_usage.E003` 의 본문."""
    where = f"USAGE['HTTP']['ROUTES'][{index}]"
    if not isinstance(raw, Mapping):
        return [f"{where}: dict 여야 한다"]
    found = [f"{where}: 모르는 칸 {extra}" for extra in sorted(set(raw) - _ROUTE_FIELDS)]
    prefix = raw.get("prefix")
    if not isinstance(prefix, str) or not prefix.startswith("/"):
        found.append(f"{where}: prefix 는 `/` 로 시작하는 경로여야 한다({prefix!r})")
    call_type = raw.get("call_type")
    if not isinstance(call_type, str) or not call_type:
        found.append(f"{where}: call_type 은 비지 않은 문자열이어야 한다({call_type!r})")
    keys = raw.get("keys", {})
    if not isinstance(keys, Mapping):
        return [*found, f"{where}: keys 는 {{이름: 출처}} dict 여야 한다"]
    for name, source in keys.items():
        if not isinstance(name, str) or not _KEY_NAME.fullmatch(name):
            found.append(f"{where}: 키 이름이 틀렸다 {name!r} — 소문자 이름")
        if not _source_ok(source):
            found.append(f"{where}: 키 {name!r} 의 출처 {source!r} — ip·user·header:<이름>")
    return found


def _source_ok(source: object) -> bool:
    if source in (IP, USER):
        return True
    return (
        isinstance(source, str)
        and source.startswith(HEADER_PREFIX)
        and _HEADER.fullmatch(source[len(HEADER_PREFIX) :]) is not None
    )


def table_problems() -> list[str]:
    section = usage_settings().get("HTTP", {})
    if not isinstance(section, Mapping):
        return ["USAGE['HTTP'] 는 dict 여야 한다"]
    raws = section.get("ROUTES", ())
    if isinstance(raws, str) or not isinstance(raws, Sequence):
        return ["USAGE['HTTP']['ROUTES'] 는 목록이어야 한다"]
    found: list[str] = []
    for index, raw in enumerate(raws):
        found += route_problems(raw, index)
    return found


def routes() -> list[Route]:
    """경로 표 — 가장 긴 접두가 먼저. 틀렸으면 `KitConfigError`(점검 `E003` 이 먼저 알린다)."""
    found = table_problems()
    if found:
        raise KitConfigError("; ".join(found))
    section = cast(Mapping[str, object], usage_settings().get("HTTP", {}))
    raws = cast(Sequence[Mapping[str, object]], section.get("ROUTES", ()))
    table = [
        Route(
            str(raw["prefix"]),
            str(raw["call_type"]),
            dict(cast(Mapping[str, str], raw.get("keys", {}))),
        )
        for raw in raws
    ]
    return sorted(table, key=lambda route: len(route.prefix), reverse=True)


def match(path: str) -> Route | None:
    for route in routes():
        if path.startswith(route.prefix):
            return route
    return None


# --- 키 값 -------------------------------------------------------------------------------


def subject_of(principal: Principal | None) -> str:
    """`kind:id` — 주체가 없으면 빈 문자열."""
    return "" if principal is None else f"{principal.kind}:{principal.sub}"


def key_value(source: str, request: HttpRequest) -> str:
    """출처 하나의 키 값 — 얻지 못하면 빈 문자열(= 키가 빠졌다)."""
    if source == IP:
        address = client_ip(request)
        return f"ip:{digest(address)}" if address else ""  # 카운터 행에 주소 원문을 남기지 않는다
    if source == USER:
        return subject_of(request_principal(request))
    return shorten(request.headers.get(source[len(HEADER_PREFIX) :], "").strip())


def key_values(route: Route, request: HttpRequest) -> dict[str, str]:
    """경로의 `keys` 마다 값을 읽는다 — 빠진 키는 담지 않는다."""
    values = {name: key_value(source, request) for name, source in route.keys.items()}
    return {name: value for name, value in values.items() if value}
