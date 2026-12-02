"""데모 MCP 주체 해석기 — 학원 직원이 웹에서 이미 로그인한 세션을 MCP 주체로 쓴다.

앱이 자기 로그인으로 인증을 끝낸 경우 키트 OAuth 토큰(`BearerMiddleware`) 없이 `/mcp` 를 부른다.
미들웨어가 요청에 올려 둔 주체(세션 사용자·멤버십·실효 스코프)를 읽을 뿐 DB 를 보지 않는다.
"""

from django.http import HttpRequest

from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import current_principal


def resolve(request: HttpRequest) -> Principal:
    return current_principal(request)  # 로그인이 없으면 401 `unauthenticated`
