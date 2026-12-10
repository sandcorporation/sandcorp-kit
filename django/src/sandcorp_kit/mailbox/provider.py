"""Slot `mailbox.provider` 의 인터페이스(어댑터가 구현한다)와 값 객체.

공급자(`provider`)는 `microsoft`·`google`. 접근·갱신·ID 토큰은 값 객체 밖으로 찍히지 않는다
(`repr` 에서 가린다) — 로그·오류·감사에 토큰이 남지 않게.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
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


@dataclass(frozen=True, slots=True)
class Folder:
    """Graph 메일 폴더 하나 — 공급자 id(`delta` 의 `folder` 인자)와 표시 이름."""

    id: str
    name: str
    parent_id: str = ""


@dataclass(frozen=True, slots=True)
class MessageHead:
    """받은 메일의 머리 — 본문은 없다. `message_id` 는 `Message-ID`, `id` 는 공급자 id."""

    id: str
    message_id: str
    conversation_id: str
    sender: str
    to: tuple[str, ...]
    in_reply_to: str
    received_at: datetime | None
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Message:
    """`get_message` — 머리와 제목·본문(`body_type` 은 `text`·`html`)."""

    head: MessageHead
    subject: str
    body_type: str
    body: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class DsnReport:
    """받은편지함의 배달 실패 보고(`report-type=delivery-status`) 하나 — 보고 메일의 공급자
    id·시각과 거기 든 원 메일의 머리(`Message-ID`·`In-Reply-To`·받는 이)·배달 못 한 주소
    (`Final-Recipient`)."""

    id: str
    received_at: datetime | None
    original_message_id: str
    original_in_reply_to: str
    original_to: tuple[str, ...]
    failed: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeltaChunk:
    """delta 한 쪽 — `next_link`(더 있음) 또는 `delta_link`(끝, 다음 조회의 시작점) 중 하나."""

    items: tuple[MessageHead, ...]
    next_link: str = field(default="", repr=False)
    delta_link: str = field(default="", repr=False)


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

    def send_mime(
        self, provider: str, *, access_token: str, mime: bytes, reply_to: str | None = None
    ) -> str | None: ...

    def revoke(self, provider: str, *, token: str) -> None: ...

    def list_folders(self, provider: str, *, access_token: str) -> list[Folder]: ...

    def delta_page(
        self,
        provider: str,
        *,
        access_token: str,
        folder: str,
        link: str | None,
        since: datetime | None,
    ) -> DeltaChunk: ...

    def get_message(self, provider: str, *, access_token: str, message_id: str) -> Message: ...

    def find_dsn(self, provider: str, *, access_token: str, since: datetime) -> list[DsnReport]: ...

    def find_sent(
        self, provider: str, *, access_token: str, since: datetime, until: datetime
    ) -> list[MessageHead]: ...
