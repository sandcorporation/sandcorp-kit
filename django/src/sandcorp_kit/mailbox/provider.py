"""Slot `mailbox.provider` 의 인터페이스(어댑터가 구현한다)와 값 객체.

공급자(`provider`)는 `microsoft`·`google`. 접근·갱신·ID 토큰은 값 객체 밖으로 찍히지 않는다
(`repr` 에서 가린다) — 로그·오류·감사에 토큰이 남지 않게.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Tokens:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_in: int
    # 공급자가 돌려준 허락 범위(원문 그대로 — 정규화는 쓰는 쪽).
    scopes: tuple[str, ...]
    id_token: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class Profile:
    account_id: str
    address: str


class ProviderError(Exception):
    """공급자가 요청을 거부했다. 상태와 짧은 오류 코드(`invalid_grant`…)만 든다 — 응답 본문은
    어디에도 싣지 않는다."""

    def __init__(self, status: int, error: str = "", retry_after: int | None = None) -> None:
        super().__init__(f"HTTP {status}" + (f" {error}" if error else ""))
        self.status = status
        self.error = error
        self.retry_after = retry_after


class Provider(Protocol):
    """Slot `mailbox.provider` — 공급자 HTTP 한 겹. 호출은 `MailboxClient` 만 한다."""

    def authorize_url(
        self, provider: str, *, redirect_uri: str, state: str, scopes: Sequence[str]
    ) -> str: ...

    def admin_consent_url(self, provider: str, *, redirect_uri: str) -> str: ...

    def exchange_code(self, provider: str, *, code: str, redirect_uri: str) -> Tokens: ...

    def refresh(self, provider: str, *, refresh_token: str, scopes: Sequence[str]) -> Tokens: ...

    def profile(self, provider: str, tokens: Tokens) -> Profile: ...

    def send_mime(self, provider: str, *, access_token: str, mime: bytes) -> str | None: ...

    def revoke(self, provider: str, *, token: str) -> None: ...
