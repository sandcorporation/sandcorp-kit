"""벡터 `slack/signature.json`·`slack/block-actions.json` — 서명 검사와 받기."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import pytest
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.slack import service, signing
from tests.slack_helpers import NOW, post, signed
from tests.vectors import Case, cases, load

pytestmark = pytest.mark.django_db

SIGNATURE = load("slack/signature.json")
BLOCK_ACTIONS = load("slack/block-actions.json")


@pytest.mark.parametrize("case", cases(SIGNATURE, {"now", "body", "timestamp", "signature"}))
def test_signature(case: Case, settings: Any) -> None:
    settings.SANDCORP_KIT = {
        **settings.SANDCORP_KIT,
        "SLACK": {"SIGNING_SECRET": SIGNATURE["fixtures"]["signing_secret"]},
    }
    headers = {
        header: case[key]
        for header, key in (
            (signing.TIMESTAMP_HEADER, "timestamp"),
            (signing.SIGNATURE_HEADER, "signature"),
        )
        if key in case
    }
    with use_clock(FixedClock(datetime.fromtimestamp(case["now"], UTC))):
        try:
            signing.verify(headers, case["body"].encode())
            got: dict[str, object] = {"ok": True}
        except KitError as error:
            got = {"error": error.code, "status": error.status}
    assert got == case["expect"]


def _row(row: Outbox) -> dict[str, object]:
    return {
        "topic": row.topic,
        "tenant": row.tenant.slug if row.tenant else None,
        "idempotency_key": row.idempotency_key,
        "payload": row.payload,
    }


@pytest.mark.parametrize(
    "case", cases(BLOCK_ACTIONS, {"payload", "raw_payload"}), ids=lambda case: case["name"]
)
def test_block_actions(case: Case, settings: Any) -> None:
    fixtures = BLOCK_ACTIONS["fixtures"]
    tenants = {slug: Tenant.objects.create(slug=slug, name=slug) for slug in fixtures["tenants"]}
    for item in fixtures["installations"]:
        service.store_installation(
            tenants[item["tenant"]], team_id=item["team_id"], bot_token=f"xoxb-{item['team_id']}"
        )
    raw = case.get("raw_payload")
    body = (
        urlencode({"payload": raw})
        if raw is not None
        else urlencode({"payload": json.dumps(case["payload"])})
    ).encode()
    with use_clock(FixedClock(NOW)):
        answer = post(body, signed(body), client=Client())
    expect = case["expect"]
    rows = list(Outbox.objects.filter(topic="slack.interaction").select_related("tenant"))
    if "error" in expect:
        assert (answer.json()["error"], answer.status_code) == (expect["error"], expect["status"])
        assert rows == []
        return
    assert answer.status_code == 200 and answer.content == b""
    assert [_row(r) for r in rows] == ([] if expect["outbox"] is None else [expect["outbox"]])
    dumped = repr([r.payload for r in rows])
    assert not any(text in dumped for text in expect.get("absent", []))
    if "security" in expect:
        assert AuditEvent.objects.filter(action=expect["security"]).count() == 1
