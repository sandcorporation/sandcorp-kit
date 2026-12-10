"""토큰·client secret 은 어디에도 남지 않는다 — 로그·감사·Outbox·오류·`repr`·HTTP 응답.

입구 표 칸: 「토큰 봉인」 줄(콜백·`ensure_access`·보내기·조회)."""

from __future__ import annotations

import json
import logging

import pytest

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.provider import ProviderError, Tokens
from sandcorp_kit.mailbox.service import ensure_access, send_mime
from sandcorp_kit.mailbox.testing import CLIENT_SECRET, FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import connect

pytestmark = pytest.mark.django_db


def test_secrets_do_not_leak_through_connect_refresh_and_send(
    sites: Sites, fakes: FakeProviders, clock: FixedClock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    answer = connect(sites.staff("mailbox.manage"), fakes)
    with with_tenant(sites.hanbit):
        row = MailConnection.objects.get()
        clock.advance(3600)
        ensure_access(row)
        send_mime(row, b"Subject: a\r\n\r\nb\r\n")
        row.refresh_from_db()
        secrets = {row.access_token, row.refresh_token, *fakes.access, *fakes.refresh}
        shown = [repr(row), str(row)]
    secrets |= {CLIENT_SECRET}
    audit = json.dumps(list(AuditEvent.objects.values_list("meta", "changes")), default=str)
    seen = [caplog.text, audit, answer["Location"], *shown]
    seen += [json.dumps(list(Outbox.objects.values_list("payload", flat=True)), default=str)]
    for secret in secrets:
        assert secret
        assert all(secret not in text for text in seen), secret


def test_value_objects_and_provider_errors_hide_tokens() -> None:
    tokens = Tokens("access-1", "refresh-1", 3600, ("User.Read",), "id-1")
    assert all(part not in repr(tokens) for part in ("access-1", "refresh-1", "id-1"))
    error = ProviderError(400, "invalid_grant")
    assert str(error) == "HTTP 400 invalid_grant"
