"""구독자가 아닌 다른 모듈의 도우미 — 효과 입구가 호출 경로가 아니라 입구 자체에서 막는지 본다."""

from __future__ import annotations

from django.core.mail import EmailMessage, send_mail

from sandcorp_kit.ai.llm import LlmProvider, LlmRequest, Message
from sandcorp_kit.ai.slots import llm_provider
from sandcorp_kit.core.outbound.transport import Transmitter
from sandcorp_kit.notify import slots
from sandcorp_kit.notify.channels import Channel

URL = "https://api.vendor.example/ping"
REQUEST = LlmRequest(
    model="fake-1", system="", messages=[Message(role="user", content="안녕")], max_tokens=8
)


def mail_by_send_mail() -> None:
    send_mail("제목", "본문", None, ["a@academy.test"])


def mail_by_message() -> None:
    EmailMessage("제목", "본문", to=["a@academy.test"]).send()


def fetch(transmitter: Transmitter) -> None:
    transmitter.fetch(URL)


def resolve_channel(kind: str) -> Channel:
    return slots.channel.resolve(kind)


def resolve_provider(name: str) -> LlmProvider:
    return llm_provider.resolve(name)


def complete(held: LlmProvider) -> None:
    held.complete(REQUEST)
