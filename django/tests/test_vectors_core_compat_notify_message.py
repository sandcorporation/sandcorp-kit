"""Message 보존 계약 벡터(`spec/vectors/core/compat/notify-message/`) — M0.2 ②.

`Message` 는 전이표 대상이 아니다. 워커 오류를 갈래로 옮긴(Y04) 뒤에도 `SendHandler` 가 남기는
결과가 같아야 한다.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest
from django.test import override_settings

from sandcorp_kit.core import worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NeedsHuman, Rejected, Transient
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.notify import service, signals, slots
from sandcorp_kit.notify.channels import TRACKS_DELIVERY
from sandcorp_kit.notify.fake import FakeChannel, Sent
from sandcorp_kit.notify.models import Message, Template
from tests.channels import adapters
from tests.vectors import Case, cases, load

VECTOR = load("core/compat/notify-message/message.json")
START = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)
NOTIFY = {
    "TENANCY": "multi",
    "ADAPTERS": adapters(),
}

# 벡터의 채널 오류 이름 → 지금 클래스.
RAISES: dict[str, Exception] = {
    "temporary": Transient("잠시 바쁨"),
    "permanent": Rejected("없는 번호"),
    "uncertain": NeedsHuman("응답 없음"),
}


class _NoLookup(FakeChannel):
    capabilities: ClassVar[frozenset[str]] = frozenset({TRACKS_DELIVERY})


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


def observe(case: Case) -> dict[str, object]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    channel = _NoLookup() if case.get("channel") == "no_lookup" else FakeChannel()
    failed: list[str] = []
    signals.message_failed.connect(
        lambda message, **_: failed.append(message.pk), weak=False, dispatch_uid="compat-nm"
    )
    try:
        with (
            override_settings(SANDCORP_KIT=NOTIFY),
            slots.channel.override({"alimtalk": channel, "sms": channel, "lms": channel}),
            with_tenant(tenant),
        ):
            Template(
                key="remind",
                channel="alimtalk",
                body="#{student} 님, 내일 수업이 있습니다",
                kakao_template_code="KA01TP0001",
                kakao_status="approved",
                fallback_template="#{student} 님, 내일 수업",
            ).save()
            message = service.send("remind", to="01000000001", vars={"student": "가상"})
            row = Outbox.objects.get(topic="notify.send")
            _arrange(case, message, row, channel)
            worker.run_once("w1")
            message.refresh_from_db()
            row.refresh_from_db()
            return {
                "message": message.status,
                "message_attempts": message.attempts,
                "message_error": message.error,
                "outbox": row.status,
                "sends": len(channel.sent),
                "fallbacks": Message.objects.filter(fallback_of=message).count(),
                "failed_signals": len(failed),
            }
    finally:
        signals.message_failed.disconnect(dispatch_uid="compat-nm")


def _arrange(case: Case, message: Message, row: Outbox, channel: FakeChannel) -> None:
    if "raise" in case:
        channel.fail.append(RAISES[case["raise"]])
    if case.get("sent_before"):
        channel.sent.append(
            Sent("alimtalk", message.recipient, "", message.body, message.idempotency_key, "p-1")
        )
    rows = Outbox.objects.filter(pk=row.pk)
    start = case["start"]
    if start == "last_attempt":
        rows.update(attempts=row.max_attempts - 1)
    elif start == "reclaimed":
        rows.update(status=Outbox.Status.SENDING, attempts=1, locked_until=START - timedelta(1))
        Message.objects.filter(pk=message.pk).update(attempts=1)
    else:
        assert start == "queued", start
    if case.get("pinned"):  # 첫 발송이 `sending` 과 함께 고정한 계정(기록 해석)
        ref = channel.account
        Message.objects.filter(pk=message.pk).update(adapter=ref.adapter, account_id=ref.id)
    if "message" in case:
        Message.objects.filter(pk=message.pk).update(status=case["message"])


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    cases(
        VECTOR, {"start", "message", "channel", "raise", "sent_before", "pinned", "was", "after"}
    ),
)
def test_message_contract(case: Case, clock: FixedClock) -> None:
    assert observe(case) == case["expect"]
