"""공급자를 부르는 유일한 곳(spec/modules/mailbox.md 「공급자 API 감쌈」) — AST 시험이 지킨다.

Slot `mailbox.provider` 를 해석하는 곳도 여기뿐이다. 서비스는 이 클라이언트만 부른다.
"""

from __future__ import annotations

from collections.abc import Sequence

from sandcorp_kit.mailbox.provider import Profile, Tokens
from sandcorp_kit.mailbox.slots import provider as provider_slot


class MailboxClient:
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

    def send_mime(self, provider: str, *, access_token: str, mime: bytes) -> str | None:
        return provider_slot.resolve().send_mime(provider, access_token=access_token, mime=mime)


client = MailboxClient()
