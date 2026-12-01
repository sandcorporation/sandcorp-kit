"""`Principal` — 모든 서비스 함수의 첫 인자(spec/modules/core.md)."""

from dataclasses import dataclass, field
from typing import Literal

PrincipalKind = Literal["user", "client", "ai", "system", "job"]
# `cli`·`migration` 은 관리 명령·데이터 마이그레이션의 `system` 주체(core.ops.system_principal).
Via = Literal["web", "api", "mcp", "ai", "job", "import", "cli", "migration"]

# 세션 로그인 주체의 iss. 토큰 주체는 발급자 URL 을 쓴다.
SESSION_ISSUER = "kit:session"


@dataclass(frozen=True, slots=True)
class Principal:
    iss: str
    sub: str
    kind: PrincipalKind
    via: Via
    # 내부 사용자 id(`AUTH_USER_MODEL` pk 의 문자열).
    # 사람 동일성 판단(자기 승인 등)은 sub 가 아니라 이것으로 한다.
    user_id: str | None = None
    client_id: str | None = None
    tenant_id: str | None = None
    membership_id: int | None = None
    scopes: frozenset[str] = field(default_factory=frozenset)
    display: str = ""
