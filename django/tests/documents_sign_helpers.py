"""전자서명 시험 도우미 — 서명 요청을 만들고 fake 채널로 간 링크·코드를 읽는다."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from io import StringIO

from django.conf import settings
from django.core import mail
from django.core.management import call_command
from django.test import Client, override_settings

from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.documents import signing
from sandcorp_kit.documents.models import Document, SignRequest
from sandcorp_kit.notify import fake
from tests.documents_helpers import PNG, Books

CONTACT = "kim@example.com"
PHONE = "010-0000-1001"
SIGN = ("documents.sign", "documents.read")
LINK = re.compile(r"/sign/([A-Za-z0-9_.-]+)/page")
DONE = re.compile(r"/completed/([A-Za-z0-9_.-]+)")
CODE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
PNG_B64 = base64.b64encode(PNG).decode()


def phone_is_fake() -> override_settings:
    """문자 채널만 fake 로(메일은 시험 메일함) — 데모 설정 위에 얹는다."""
    conf = dict(settings.SANDCORP_KIT)
    conf["SLOTS"] = {"notify.channel": {"email": "smtp", "sms": "fake", "lms": "fake"}}
    return override_settings(SANDCORP_KIT=conf)


def worker() -> None:
    call_command("kit_worker", "--once", stdout=StringIO())


@dataclass(frozen=True)
class Got:
    subject: str
    body: str


def inbox(recipient: str) -> list[Got]:
    """받는이에게 간 것 — 메일은 시험 메일함(locmem), 문자는 fake 채널 기록."""
    if "@" in recipient:
        return [Got(str(m.subject), str(m.body)) for m in mail.outbox if recipient in m.to]
    return [Got(s.subject, s.body) for s in fake.JOURNAL if s.recipient == recipient]


def last_body(recipient: str) -> str:
    worker()
    return inbox(recipient)[-1].body


@dataclass
class Link:
    request: SignRequest
    token: str
    books: Books

    @property
    def tenant(self) -> object:
        return self.books.hanbit

    def code(self, client: Client | None = None) -> str:
        """코드를 보내게 하고 fake 채널이 받은 코드를 읽는다."""
        before = len(inbox(self.request.signer_contact))
        if client is not None:
            assert client.post(f"/kit/documents/sign/{self.token}/code").status_code == 200
        else:
            signing.send_code(self.token)
        worker()
        sent = inbox(self.request.signer_contact)
        assert len(sent) == before + 1
        found = CODE.search(sent[-1].body)
        assert found is not None
        return found.group(1)

    def access(self) -> str:
        return signing.verify_code(self.token, self.code()).token

    def viewed(self) -> str:
        """코드 확인 + 문서 열람까지 마친 열람 증표."""
        access = self.access()
        signing.serve_document(self.token, access)
        return access

    def reload(self) -> SignRequest:
        with with_tenant(self.books.hanbit):
            return SignRequest.objects.get(pk=self.request.pk)


def request_link(
    books: Books,
    document: Document | None = None,
    *,
    contact: str = CONTACT,
    name: str = "김서명",
    ttl_days: int | None = None,
) -> Link:
    """문서를 발행하고(없으면) 서명을 요청해, 서명자가 받은 링크를 돌려준다."""
    doc = document or books.issue()
    with with_tenant(books.hanbit):
        req = signing.request_signature(
            books.who(*SIGN),
            doc.pk,
            signer_name=name,
            signer_contact=contact,
            ttl_days=ttl_days,
        )
    recipient = contact.lower() if "@" in contact else "01000001001"
    worker()
    found = LINK.search(inbox(recipient)[-1].body)
    assert found is not None
    return Link(req, found.group(1), books)
