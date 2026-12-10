"""interactivity 받기 — 서명·테넌트 결정·재전송 막기(입구 `POST /kit/slack/interactivity/`)."""

from __future__ import annotations

from urllib.parse import urlencode

import pytest
from django.test import Client
from django.test.utils import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import worker
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.slack import fake
from tests.slack_helpers import (
    SECRET,
    TS,
    Recorder,
    Workspace,
    block_actions,
    connect,
    form_body,
    post,
    signed,
)


def _rows() -> list[Outbox]:
    return list(Outbox.objects.filter(topic="slack.interaction").select_related("tenant"))


def _reasons(action: str) -> list[object]:
    return [e.meta["reason"] for e in AuditEvent.objects.filter(action=action)]


def test_signed_click_is_answered_empty_and_becomes_one_outbox_row(space: Workspace) -> None:
    body = form_body(block_actions())
    answer = post(body, signed(body))
    assert answer.status_code == 200 and answer.content == b""
    (row,) = _rows()
    assert row.tenant == space.tenant and row.idempotency_key == "slack:T0001:trigger-1"


def test_the_same_request_twice_runs_the_handler_once(space: Workspace, recorder: Recorder) -> None:
    body = form_body(block_actions())
    assert post(body, signed(body)).status_code == 200
    assert post(body, signed(body)).status_code == 200  # Slack 재전송
    assert len(_rows()) == 1
    assert worker.run_once("w").done == 1
    assert len(recorder.actions) == 1


def test_a_wrong_signature_is_refused_and_leaves_nothing(space: Workspace) -> None:
    body = form_body(block_actions())
    answer = post(body, signed(body, secret="another-secret-0000"))
    assert (answer.status_code, answer.json()["error"]) == (401, "invalid_signature")
    assert _rows() == [] and _reasons("slack.signature") == ["invalid"]


def test_a_changed_body_fails_the_signature(space: Workspace) -> None:
    body = form_body(block_actions())
    headers = signed(body)
    assert post(body + b"0", headers).status_code == 401
    assert _rows() == []


def test_the_five_minute_window_is_inclusive(space: Workspace) -> None:
    body = form_body(block_actions())
    assert post(body, signed(body, ts=str(int(TS) - 300))).status_code == 200
    late = post(body, signed(body, ts=str(int(TS) - 301)))
    assert (late.status_code, late.json()["error"]) == (401, "signature_expired")
    assert _reasons("slack.signature") == ["expired"]


@pytest.mark.parametrize("drop", ["X-Slack-Signature", "X-Slack-Request-Timestamp"])
def test_missing_headers_are_a_bad_request(space: Workspace, drop: str) -> None:
    body = form_body(block_actions())
    answer = post(body, {k: v for k, v in signed(body).items() if k != drop})
    assert answer.status_code == 400 and _reasons("slack.signature") == ["missing_header"]


def test_a_malformed_signature_is_a_bad_request(space: Workspace) -> None:
    body = form_body(block_actions())
    answer = post(body, signed(body, signature="v0=ABC"))
    assert answer.status_code == 400 and _reasons("slack.signature") == ["malformed_header"]


def test_no_signing_secret_means_no_request_passes(space: Workspace) -> None:
    kit = {k: v for k, v in kit_settings().items() if k != "SLACK"}
    with override_settings(SANDCORP_KIT=kit):
        body = form_body(block_actions())
        assert post(body, signed(body)).status_code == 500
    assert _rows() == []


def test_the_tenant_is_decided_by_the_team_in_the_signed_body(
    space: Workspace, dasom: Tenant
) -> None:
    other = connect(dasom, team="T0002", token="xoxb-fake-token-2")
    body = form_body(block_actions(team="T0002", user="U0001"))
    assert post(body, signed(body)).status_code == 200
    (row,) = _rows()
    assert row.tenant == other.tenant


def test_a_forged_tenant_header_and_query_are_ignored(space: Workspace, dasom: Tenant) -> None:
    connect(dasom, team="T0002", token="xoxb-fake-token-2")
    body = form_body(block_actions())  # 한빛의 team
    answer = Client().post(
        "/kit/slack/interactivity/?tenant=dasom",
        data=body,
        content_type="application/x-www-form-urlencoded",
        headers={**signed(body), "X-Tenant": "dasom"},
    )
    assert answer.status_code == 200
    (row,) = _rows()
    assert row.tenant == space.tenant


def test_an_unknown_team_is_dropped_with_a_security_record(space: Workspace) -> None:
    body = form_body(block_actions(team="T9999"))
    answer = post(body, signed(body))
    assert answer.status_code == 200 and answer.content == b""
    assert _rows() == [] and _reasons("slack.unknown_team") == ["no_installation"]


def test_an_installation_of_another_tenant_never_receives_this_teams_click(
    space: Workspace, dasom: Tenant
) -> None:
    connect(dasom, team="T0002", token="xoxb-fake-token-2")
    body = form_body(block_actions(team="T0003"))
    assert post(body, signed(body)).status_code == 200
    assert _rows() == []


@pytest.mark.parametrize(
    "payload",
    ["{nope", "[]", '{"type": "block_actions"}'],
    ids=["not_json", "not_object", "fields_missing"],
)
def test_a_bad_payload_is_a_bad_request(space: Workspace, payload: str) -> None:
    body = urlencode({"payload": payload}).encode()
    answer = post(body, signed(body))
    assert (answer.status_code, answer.json()["error"]) == (400, "invalid_args")
    assert _rows() == []


def test_a_body_over_one_megabyte_is_refused_before_any_work(space: Workspace) -> None:
    body = b"payload=" + b"a" * (1024 * 1024 + 1)
    assert post(body, signed(body)).status_code == 400


def test_ignored_kinds_are_answered_empty(space: Workspace) -> None:
    modal = {k: v for k, v in block_actions().items() if k not in ("channel", "message")}
    other: dict[str, object] = {"type": "view_submission", "team": {"id": "T0001"}}
    for payload in (other, modal):
        body = form_body(payload)
        answer = post(body, signed(body))
        assert answer.status_code == 200 and answer.content == b""
    assert _rows() == []


def test_the_signing_secret_and_bot_token_stay_out_of_records(space: Workspace) -> None:
    body = form_body(block_actions())
    post(body, signed(body, secret="another-secret-0000"))
    post(body, signed(body))
    worker.run_once("w")
    dumped = repr(list(AuditEvent.objects.values("action", "meta", "changes")))
    dumped += repr(list(Outbox.objects.values("payload", "last_error")))
    assert SECRET not in dumped and "another-secret-0000" not in dumped
    assert not any(t in dumped for t in fake.WORKSPACES)
