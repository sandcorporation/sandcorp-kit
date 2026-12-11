"""공급자를 부르는 유일한 곳(spec/modules/mailbox.md 「공급자 API 감쌈」) — AST 시험이 지킨다.

Slot `mailbox.provider` 를 해석하는 곳도 여기뿐이다. 서비스는 이 클라이언트만 부른다.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast

from sandcorp_kit.mailbox.provider import (
    DeltaChunk,
    DsnReport,
    Folder,
    Message,
    MessageHead,
    Profile,
    Tokens,
)
from sandcorp_kit.mailbox.slots import provider as provider_slot


class MailboxClient:
    def configured_providers(self) -> frozenset[str]:
        """키 쌍이 완전한 공급자. 어댑터가 이 메서드를 안 내면 둘 다 설정된 것으로 본다."""
        adapter = provider_slot.resolve()
        found = getattr(adapter, "configured_providers", None)
        if found is None:
            return frozenset({"google", "microsoft"})
        return cast(frozenset[str], found())

    def authorize_url(
        self, provider: str, *, redirect_uri: str, state: str, scopes: Sequence[str]
    ) -> str:
        return provider_slot.resolve().authorize_url(
            provider, redirect_uri=redirect_uri, state=state, scopes=scopes
        )

    def admin_consent_url(self, provider: str, *, redirect_uri: str) -> str:
        return provider_slot.resolve().admin_consent_url(provider, redirect_uri=redirect_uri)

    def exchange_code(self, provider: str, *, code: str, redirect_uri: str) -> Tokens:
        return provider_slot.resolve().exchange_code(provider, code=code, redirect_uri=redirect_uri)

    def refresh(self, provider: str, *, refresh_token: str, scopes: Sequence[str]) -> Tokens:
        return provider_slot.resolve().refresh(provider, refresh_token=refresh_token, scopes=scopes)

    def revoke(self, provider: str, *, token: str) -> None:
        provider_slot.resolve().revoke(provider, token=token)

    def profile(self, provider: str, tokens: Tokens) -> Profile:
        return provider_slot.resolve().profile(provider, tokens)

    def send_mime(
        self, provider: str, *, access_token: str, mime: bytes, reply_to: str | None = None
    ) -> str | None:
        return provider_slot.resolve().send_mime(
            provider, access_token=access_token, mime=mime, reply_to=reply_to
        )

    def list_folders(self, provider: str, *, access_token: str) -> list[Folder]:
        return provider_slot.resolve().list_folders(provider, access_token=access_token)

    def delta_page(
        self,
        provider: str,
        *,
        access_token: str,
        folder: str,
        link: str | None,
        since: datetime | None,
    ) -> DeltaChunk:
        return provider_slot.resolve().delta_page(
            provider, access_token=access_token, folder=folder, link=link, since=since
        )

    def get_message(self, provider: str, *, access_token: str, message_id: str) -> Message:
        return provider_slot.resolve().get_message(
            provider, access_token=access_token, message_id=message_id
        )

    def find_dsn(self, provider: str, *, access_token: str, since: datetime) -> list[DsnReport]:
        return provider_slot.resolve().find_dsn(provider, access_token=access_token, since=since)

    def find_sent(
        self, provider: str, *, access_token: str, since: datetime, until: datetime
    ) -> list[MessageHead]:
        return provider_slot.resolve().find_sent(
            provider, access_token=access_token, since=since, until=until
        )


client = MailboxClient()
