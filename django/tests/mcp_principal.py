"""주체 해석기 시험 도우미 — 점 경로로 불리는 함수는 시험 모듈이 아니라 여기 둔다
(시험 모듈은 pytest 가 다른 이름으로 적재해 점 경로로 읽으면 사본이 둘이 된다)."""

from __future__ import annotations

from typing import cast

from django.http import HttpRequest

from sandcorp_kit.auth.resource import ACCESS_TOKEN_ATTR
from sandcorp_kit.core.errors import NotPermitted, Unauthenticated
from sandcorp_kit.core.principal import Principal

RESOLVER = "tests.mcp_principal.resolve"
PROBE = "tests.mcp_principal.probe"
SECRET = "비밀-토큰-원문-9f3"
CALLS: list[str] = []
PROBED: list[object] = []


def resolve(request: HttpRequest) -> Principal:
    """앱이 인증을 끝내고 요청에 올려 둔 값(여기서는 헤더)으로 주체를 만든다 — DB 를 안 본다."""
    CALLS.append(request.path)
    who = request.headers.get("X-App-User")
    if who is None:
        raise Unauthenticated("앱 로그인이 필요하다")
    if who == "blocked":
        raise NotPermitted("차단된 사용자")
    if who == "boom":
        raise RuntimeError(f"앱 DB 연결 실패 {SECRET}")
    if who == "wrong-type":
        return cast(Principal, {"sub": who})
    scopes = frozenset(request.headers.get("X-App-Scopes", "").split())
    return Principal(
        iss="app:legacy",
        sub=who,
        kind="user",
        via="web",  # 해석기가 뭐라 해도 MCP 입구는 `mcp` 로 고정한다
        user_id=None if who == "service" else "7",
        tenant_id=request.headers.get("X-App-Tenant"),
        scopes=scopes,
        display=who,
    )


def probe(request: HttpRequest) -> Principal:
    PROBED.append(getattr(request, ACCESS_TOKEN_ATTR, "absent"))
    return Principal(iss="i", sub="s", kind="user", via="web", scopes=frozenset({"thing.read"}))
