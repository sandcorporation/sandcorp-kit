"""`spec/vectors/core/compat/outbound/social.json` 실행기 — 소셜 로그인 바깥 호출 호환 벡터."""

import json
from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.auth.outbound import Outbound, Reply, use_transport
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.social import fake_providers, social_login
from tests.vectors import Case, cases, load

pytestmark = pytest.mark.django_db

VECTOR = load("core/compat/outbound/social.json")
SUBS = VECTOR["fixtures"]["subs"]
KEYS = {"provider", "replies", "dns", "was"}


def _reply(spec: dict[str, object]) -> Reply:
    if spec.get("fail"):
        raise OSError("연결 실패")
    if "size" in spec:
        body = b"x" * int(str(spec["size"]))
    elif "text" in spec:
        body = str(spec["text"]).encode()
    else:
        body = json.dumps(spec.get("json")).encode()
    return Reply(int(str(spec.get("status", 200))), body)


@pytest.mark.parametrize("case", cases(VECTOR, KEYS))
def test_social_compat(case: Case) -> None:
    provider = case["provider"]
    user = User.objects.create_user("kim")
    ExternalIdentity.objects.create(
        user=user, provider=provider, provider_sub=SUBS[provider], linked_at=datetime.now(UTC)
    )
    replies = case.get("replies", {})
    with (
        use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))),
        fake_providers() as fakes,
    ):

        def transport(call: Outbound) -> Reply:
            if call.url in replies:
                return _reply(replies[call.url])
            return fakes(call)

        with use_transport(transport):
            response = social_login(Client(), fakes, provider, SUBS[provider])
    expect = case["expect"]
    body = response.json()
    if expect["status"] == 200:
        assert (response.status_code, body["status"]) == (200, expect["result"])
        return
    assert (response.status_code, body["error"]) == (expect["status"], expect["error"])
    reasons = AuditEvent.objects.filter(kind="security", action="auth.login.failed")
    assert list(reasons.values_list("meta__reason", flat=True)) == [f"social_{expect['reason']}"]
