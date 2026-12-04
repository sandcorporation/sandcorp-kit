"""`spec/vectors/auth/social.json` 실행기 — 가짜 제공자 셋으로 HTTP 콜백까지."""

from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.auth.models import ExternalIdentity
from sandcorp_kit.core.clock import FixedClock, use_clock
from tests.social import callback, fake_providers, start
from tests.vectors import Case, cases, load

VECTOR = load("auth/social.json")
pytestmark = pytest.mark.django_db


def _signed_in(client: Client) -> bool:
    return client.get("/kit/auth/session/").status_code == 200


@pytest.mark.parametrize("case", cases(VECTOR, {"provider", "as", "tamper"}))
def test_social_vector(case: Case) -> None:
    fixtures = VECTOR["fixtures"]
    provider, tamper = case["provider"], case["tamper"]
    users = {n: User.objects.create_user(n, u["email"], "pw") for n, u in fixtures["users"].items()}
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    for name, sub in fixtures["identities"][provider].items():
        ExternalIdentity.objects.create(
            user=users[name], provider=provider, provider_sub=sub, linked_at=clock.now()
        )
    sub = fixtures["subs"][provider][case["as"]]
    known = {"callback_state", "drop_attempt", "advance", "deny", "drop_code", "replay_code"}
    assert not (tamper.keys() - known - {"fake", "session_verifier"}), tamper
    client = Client()
    with use_clock(clock), fake_providers() as fakes:
        url = start(client, provider)
        query = fakes.authorize(url, sub=sub, deny=tamper.get("deny", False))
        if tamper.get("replay_code"):
            first = Client()
            assert callback(first, provider, fakes.authorize(start(first, provider), sub=sub))
            used = dict(query)
            assert callback(Client(), provider, used)  # 다른 브라우저 — state 불일치
            # 같은 코드를 새 시도(맞는 state)로 다시 낸다.
            fakes.codes.clear()
            query = {"code": used["code"], "state": query["state"]}
        if "callback_state" in tamper:
            query["state"] = tamper["callback_state"]
        if tamper.get("drop_code"):
            query.pop("code", None)
        if tamper.get("drop_attempt"):
            session = client.session
            session.pop("kit_auth.social")
            session.save()
        if "session_verifier" in tamper:
            session = client.session
            session["kit_auth.social"]["verifier"] = tamper["session_verifier"]
            session.save()
        clock.advance(tamper.get("advance", 0))
        fakes.tamper.update(tamper.get("fake", {}))
        response = callback(client, provider, query)
    body = response.json()
    got = {
        "status": response.status_code,
        "error": body.get("error"),
        "reason": body.get("reason"),
        "signed_in": _signed_in(client),
    }
    assert got == case["expect"]
