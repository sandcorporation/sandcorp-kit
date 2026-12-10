"""설치 줄·카드 종류 등록·fake Slack 어댑터."""

from __future__ import annotations

import pytest
from django.core.exceptions import ImproperlyConfigured

from sandcorp_kit.core.errors import Conflict, NotPermitted, Rejected, Transient
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.slack import fake, service
from sandcorp_kit.slack.cards import CARD_KINDS, CardKind, CardView, kind_for_prefix
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackInstallation
from tests.slack_helpers import TOKEN, Recorder, Workspace


def test_one_live_installation_per_team_and_per_tenant(
    hanbit: Tenant, dasom: Tenant, recorder: Recorder
) -> None:
    first = service.store_installation(hanbit, team_id="T0001", bot_token="xoxb-a")
    assert (first.status, first.live_team_id, first.live_tenant_id) == (
        "connected",
        "T0001",
        hanbit.pk,
    )
    with pytest.raises(Conflict) as taken:
        service.store_installation(dasom, team_id="T0001", bot_token="xoxb-b")
    assert taken.value.code == "team_taken"
    with pytest.raises(Conflict) as already:
        service.store_installation(hanbit, team_id="T0002", bot_token="xoxb-c")
    assert already.value.code == "already_connected"
    assert SlackInstallation.objects.count() == 1


def test_reinstalling_the_same_team_only_replaces_the_token(hanbit: Tenant) -> None:
    first = service.store_installation(
        hanbit, team_id="T0001", bot_token="xoxb-a", bot_user_id="U1"
    )
    again = service.store_installation(
        hanbit, team_id="T0001", bot_token="xoxb-b", bot_user_id="U2"
    )
    assert again.pk == first.pk and SlackInstallation.objects.count() == 1
    found = service.find_connected("T0001")
    assert found is not None and (found.secret, found.bot_user_id) == ("xoxb-b", "U2")
    assert found.tenant == hanbit and service.find_connected("T9999") is None


@pytest.mark.parametrize("other_tenant", [False, True])
def test_losing_the_insert_race_for_the_same_team_reads_the_winner(
    hanbit: Tenant, dasom: Tenant, monkeypatch: pytest.MonkeyPatch, other_tenant: bool
) -> None:
    """같은 team 콜백 둘이 겹쳐 진 쪽: 같은 테넌트면 재설치로 성공, 다른 테넌트면 team_taken."""
    winner = service.store_installation(hanbit, team_id="T0001", bot_token="xoxb-a")
    real = service._lock_live
    calls: list[str] = []

    def blind_first(team_id: str) -> SlackInstallation | None:
        calls.append(team_id)
        return None if len(calls) == 1 else real(team_id)  # 첫 조회 땐 아직 승자가 안 보였다

    monkeypatch.setattr(service, "_lock_live", blind_first)
    if other_tenant:
        with pytest.raises(Conflict) as taken:
            service.store_installation(dasom, team_id="T0001", bot_token="xoxb-b")
        assert taken.value.code == "team_taken"
        return
    again = service.store_installation(hanbit, team_id="T0001", bot_token="xoxb-b")
    assert again.pk == winner.pk and SlackInstallation.objects.count() == 1
    found = service.find_connected("T0001")
    assert found is not None and found.secret == "xoxb-b" and found.status == "connected"


def test_the_conflict_message_never_names_the_token(hanbit: Tenant, dasom: Tenant) -> None:
    service.store_installation(hanbit, team_id="T0001", bot_token="xoxb-secret-a")
    with pytest.raises(Conflict) as error:
        service.store_installation(dasom, team_id="T0001", bot_token="xoxb-secret-b")
    assert "xoxb" not in str(error.value)


def test_card_kind_registration_is_checked(recorder: Recorder) -> None:
    def handle(ctx: object) -> str:
        return ""

    def render(tenant: Tenant, target_id: str) -> CardView:
        return CardView("", "")

    for prefix in ("", "a:b"):
        with pytest.raises(ImproperlyConfigured):
            CARD_KINDS.override({"x": CardKind("x", prefix, handle, render)})
    with CARD_KINDS.override({"demo": recorder.kind()}):
        with pytest.raises(ImproperlyConfigured, match="겹친다"):
            CARD_KINDS.override({"other": CardKind("other", "demo", handle, render)})
        with pytest.raises(ImproperlyConfigured):
            CARD_KINDS.override({"wrong-name": CardKind("x", "p", handle, render)})
        assert kind_for_prefix("demo") is not None and kind_for_prefix("nope") is None


def test_fake_slack_answers_like_slack(space: Workspace) -> None:
    client = SlackClient(space.installation)
    posted = client.post_message("C0001", "안녕")
    assert posted.channel == "C0001" and posted.ts.startswith("1700000000.")
    client.update_message("C0001", posted.ts, "고침")
    assert space.fake.messages[("C0001", posted.ts)].text == "고침"

    with pytest.raises(Rejected) as missing:
        client.post_message("C9999", "x")
    assert (str(missing.value), missing.value.code) == ("channel_not_found", "slack_channel")
    space.fake.channels["C0002"] = False
    with pytest.raises(Rejected, match="not_in_channel"):
        client.post_message("C0002", "x")
    with pytest.raises(Rejected, match="message_not_found"):
        client.update_message("C0001", "1.1", "x")
    with pytest.raises(Rejected, match="user_not_found"):
        client.users_info("U404")

    space.fake.fail.append(Transient("ratelimited"))
    with pytest.raises(Transient):
        client.post_message("C0001", "x")
    assert client.post_message("C0001", "다시").ts != posted.ts


def test_a_revoked_token_is_invalid_auth(space: Workspace) -> None:
    fake.WORKSPACES.pop(TOKEN)
    with pytest.raises(NotPermitted) as error:
        SlackClient(space.installation).post_message("C0001", "x")
    assert (str(error.value), error.value.code) == ("invalid_auth", "slack_auth_invalid")
    assert TOKEN not in str(error.value)
