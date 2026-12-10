"""설치(OAuth v2) — 시작·콜백·연결 끊기, 입구마다 성공·거부."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound, NotPermitted, Transient
from sandcorp_kit.core.models import Membership, Outbox, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.slack import fake, service
from sandcorp_kit.slack.models import SlackCard, SlackInstallation, SlackInstallState
from sandcorp_kit.slack.states import INSTALLATIONS
from tests.people import member
from tests.slack_helpers import (
    CALLBACK,
    DISCONNECT,
    INSTALL,
    NOW,
    RETURN,
    TEAM,
    TOKEN,
    Recorder,
    block_actions,
    callback,
    connect,
    form_body,
    manager,
    post,
    signed,
    start_install,
    tenant_header,
)
from tests.vectors import load

pytestmark = pytest.mark.django_db

NEW_TOKEN = "xoxb-new-granted-token"


def _rows() -> list[SlackInstallation]:
    return list(SlackInstallation.objects.order_by("installed_at", "pk"))


def _cards(tenant: Tenant, row: SlackInstallation) -> int:
    with with_tenant(tenant):
        return SlackCard.objects.filter(installation=row).count()


def _events(action: str) -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=action))


def _install(
    client: Client, tenant: Tenant, code: str = "code-1", team: str = TEAM
) -> dict[str, str]:
    """시작 → fake 승인 → 콜백. 돌려보낸 쿼리를 준다."""
    fake.grant(code, team, bot_token=NEW_TOKEN)
    state = start_install(client, tenant)
    status, query = callback(client, code=code, state=state)
    assert status == 302
    return query


# --- 시작 ---


def test_start_writes_a_state_row_and_gives_the_authorize_url(hanbit: Tenant) -> None:
    client = manager(hanbit)
    reply = client.post(INSTALL, headers=tenant_header(hanbit))
    assert reply.status_code == 200
    url = reply.json()["authorize_url"]
    assert url.startswith("https://slack.com/oauth/v2/authorize?")
    assert "redirect_uri=https%3A%2F%2Fdemo.example.com%2Fkit%2Fslack%2Foauth%2Fcallback%2F" in url
    row = SlackInstallState.objects.get()
    assert (row.tenant_id, row.used_at) == (hanbit.pk, None)
    assert row.expires_at == NOW + timedelta(minutes=10)
    assert row.nonce in url and row.started_by.isdigit()


def test_start_refuses_without_the_scope_login_csrf_or_membership(
    hanbit: Tenant, dasom: Tenant
) -> None:
    assert Client().post(INSTALL, headers=tenant_header(hanbit)).status_code == 401
    reader = manager(hanbit, "reader", "slack.read")
    assert reader.post(INSTALL, headers=tenant_header(hanbit)).status_code == 403
    # 한빛 관리자가 다솜 문맥을 달라고 해도 멤버십이 없다.
    boss = manager(hanbit, "boss")
    assert boss.post(INSTALL, headers=tenant_header(dasom)).status_code == 403
    checked = Client(enforce_csrf_checks=True)
    checked.force_login(member(hanbit, "csrf").user)
    assert checked.post(INSTALL, headers=tenant_header(hanbit)).status_code == 403
    assert not SlackInstallState.objects.exists()


def test_start_needs_a_user_with_a_tenant(hanbit: Tenant) -> None:
    from sandcorp_kit.slack import install

    robot = Principal(
        iss="x", sub="c1", kind="client", via="api", tenant_id=hanbit.pk, scopes=frozenset({"*"})
    )
    with pytest.raises(NotPermitted) as refused:
        install.start(robot)
    assert refused.value.code == "slack_user_required"
    assert not SlackInstallState.objects.exists()


# --- 콜백 성공 ---


def test_connect_stores_the_installation_with_a_sealed_token(hanbit: Tenant) -> None:
    client = manager(hanbit)
    assert _install(client, hanbit) == {"slack": "connected"}
    (row,) = _rows()
    assert (row.tenant_id, row.team_id, row.status) == (hanbit.pk, TEAM, "connected")
    assert (row.live_team_id, row.live_tenant_id) == (TEAM, hanbit.pk)
    assert row.secret == NEW_TOKEN and row.installed_by == "U0001"
    with connection.cursor() as cursor:
        cursor.execute("SELECT bot_token FROM kit_slack_slackinstallation")
        stored = cursor.fetchone()
    assert stored is not None and NEW_TOKEN not in stored[0]
    (event,) = _events("slack.installed")
    assert (event.tenant_id, event.target_id, event.actor_kind) == (hanbit.pk, row.pk, "user")
    assert SlackInstallState.objects.get().used_at == NOW


def test_the_callback_takes_the_tenant_only_from_the_state_row(
    hanbit: Tenant, dasom: Tenant
) -> None:
    both = manager(hanbit)
    user = Membership.objects.get(tenant=hanbit).user
    other = Membership.objects.create(tenant=dasom, user=user, status="active")
    RoleAssignment.objects.create(
        membership=other,
        role=Role.objects.create(tenant=dasom, key="d", name="d", scopes=["slack.manage"]),
    )
    fake.grant("c", TEAM, bot_token=NEW_TOKEN)
    state = start_install(both, hanbit)
    # 다솜을 가리키는 헤더를 달아도 한빛 줄에 연결된다.
    status, query = callback(both, code="c", state=state, headers=tenant_header(dasom))
    assert (status, query) == (302, {"slack": "connected"})
    assert [(r.tenant_id, r.team_id) for r in _rows()] == [(hanbit.pk, TEAM)]


def test_reinstalling_the_same_team_only_replaces_the_token(
    hanbit: Tenant, recorder: Recorder
) -> None:
    first = connect(hanbit)
    client = manager(hanbit)
    assert _install(client, hanbit) == {"slack": "connected"}
    (row,) = _rows()
    assert row.pk == first.installation.pk and row.secret == NEW_TOKEN
    assert _cards(hanbit, row) == 1  # 카드는 그대로


# --- 콜백 거부 ---


def test_a_state_works_once(hanbit: Tenant) -> None:
    client = manager(hanbit)
    fake.grant("c1", TEAM, bot_token=NEW_TOKEN)
    state = start_install(client, hanbit)
    assert callback(client, code="c1", state=state)[1] == {"slack": "connected"}
    fake.grant("c2", "T0002", bot_token="xoxb-two")
    assert callback(client, code="c2", state=state)[1] == {
        "slack": "error",
        "reason": "state_mismatch",
    }
    assert [r.team_id for r in _rows()] == [TEAM]
    assert "c2" in fake.GRANTS  # 두 번째는 Slack 에 가지도 않았다
    assert _events("slack.install_state")[0].meta["reason"] == "used"


def test_another_person_cannot_finish_and_does_not_burn_the_state(hanbit: Tenant) -> None:
    starter, other = manager(hanbit), manager(hanbit, "kang")
    fake.grant("c", TEAM, bot_token=NEW_TOKEN)
    state = start_install(starter, hanbit)
    assert callback(other, code="c", state=state)[1]["reason"] == "state_mismatch"
    assert callback(Client(), code="c", state=state)[1]["reason"] == "state_mismatch"
    assert not _rows() and SlackInstallState.objects.get().used_at is None
    assert callback(starter, code="c", state=state)[1] == {"slack": "connected"}
    assert {e.meta["reason"] for e in _events("slack.install_state")} == {"wrong_user"}


def test_the_starter_must_still_hold_the_scope_and_membership(hanbit: Tenant) -> None:
    client = manager(hanbit)
    fake.grant("c", TEAM, bot_token=NEW_TOKEN)
    state = start_install(client, hanbit)
    Role.objects.filter(tenant=hanbit).update(scopes=["slack.read"])
    assert callback(client, code="c", state=state)[1]["reason"] == "state_mismatch"
    Role.objects.filter(tenant=hanbit).update(scopes=["slack.manage"])
    Membership.objects.filter(tenant=hanbit).update(status="suspended")
    assert callback(client, code="c", state=state)[1]["reason"] == "state_mismatch"
    assert not _rows() and "c" in fake.GRANTS
    assert {e.meta["reason"] for e in _events("slack.install_state")} == {
        "scope_lost",
        "not_a_member",
    }


def test_an_expired_state_is_refused(hanbit: Tenant) -> None:
    client = manager(hanbit)
    fake.grant("c", TEAM, bot_token=NEW_TOKEN)
    state = start_install(client, hanbit)
    with use_clock(FixedClock(NOW + timedelta(minutes=10, seconds=1))):
        assert callback(client, code="c", state=state)[1]["reason"] == "state_mismatch"
    assert not _rows() and "c" in fake.GRANTS
    with use_clock(FixedClock(NOW + timedelta(minutes=9, seconds=59))):
        assert callback(client, code="c", state=state)[1] == {"slack": "connected"}


@pytest.mark.parametrize("tamper", ["", "x", "{nonce}.", "{nonce}.{sig}0", "nope.{sig}", ".{sig}"])
def test_a_forged_or_malformed_state_is_refused(hanbit: Tenant, tamper: str) -> None:
    client = manager(hanbit)
    fake.grant("c", TEAM, bot_token=NEW_TOKEN)
    nonce, sig = start_install(client, hanbit).split(".")
    forged = tamper.format(nonce=nonce, sig=sig)
    assert callback(client, code="c", state=forged)[1]["reason"] == "state_mismatch"
    assert not _rows() and SlackInstallState.objects.get().used_at is None


def test_a_state_signed_for_another_tenant_or_person_is_refused(
    hanbit: Tenant, dasom: Tenant
) -> None:
    client = manager(hanbit)
    state = start_install(client, hanbit)
    # 줄의 테넌트를 바꾸면 서명이 맞지 않는다.
    SlackInstallState.objects.update(tenant=dasom)
    assert callback(client, code="c", state=state)[1]["reason"] == "state_mismatch"
    assert _events("slack.install_state")[0].meta["reason"] == "bad_signature"


def test_cancelling_consumes_nothing_but_other_errors_burn_the_state(hanbit: Tenant) -> None:
    client = manager(hanbit)
    state = start_install(client, hanbit)
    assert callback(client, error="access_denied", state=state) == (
        302,
        {"slack": "error", "reason": "cancelled"},
    )
    assert not _rows() and SlackInstallState.objects.get().used_at is None
    assert callback(client, error="invalid_scope", state=state)[1]["reason"] == "slack_error"
    assert SlackInstallState.objects.get().used_at == NOW
    assert (
        callback(client, state=start_install(client, hanbit))[1]["reason"] == "slack_error"
    )  # 코드 없음


def test_a_slack_failure_is_slack_error_and_burns_the_state(hanbit: Tenant) -> None:
    client = manager(hanbit)
    state = start_install(client, hanbit)
    assert callback(client, code="never-granted", state=state)[1]["reason"] == "slack_error"
    assert not _rows() and SlackInstallState.objects.get().used_at == NOW
    fake.grant("c", TEAM, bot_token=NEW_TOKEN).fail.append(Transient("ratelimited"))
    again = start_install(client, hanbit)
    assert callback(client, code="c", state=again)[1]["reason"] == "slack_error"
    assert not _rows()


def test_a_team_connected_elsewhere_is_team_taken(
    hanbit: Tenant, dasom: Tenant, recorder: Recorder
) -> None:
    taken = connect(dasom)
    client = manager(hanbit)
    assert _install(client, hanbit)["reason"] == "team_taken"
    assert [(r.pk, r.secret) for r in _rows()] == [(taken.installation.pk, TOKEN)]
    (event,) = _events("slack.install")
    assert (event.meta["reason"], event.tenant_id, event.result) == (
        "team_taken",
        hanbit.pk,
        "denied",
    )


def test_a_second_team_in_one_tenant_is_already_connected(
    hanbit: Tenant, recorder: Recorder
) -> None:
    kept = connect(hanbit)
    client = manager(hanbit)
    assert _install(client, hanbit, team="T0002")["reason"] == "already_connected"
    (row,) = _rows()
    assert (row.pk, row.team_id, row.secret) == (kept.installation.pk, TEAM, TOKEN)
    assert _events("slack.install")[0].meta["reason"] == "already_connected"


def test_the_return_url_is_a_same_site_path(hanbit: Tenant, settings: Any) -> None:
    client = manager(hanbit)
    reply = client.get(CALLBACK, {"state": "x"})
    assert reply["Location"] == f"{RETURN}?slack=error&reason=state_mismatch"
    cases = (("https://evil.example/x", "/?slack"), ("/app?tab=1", "/app?tab=1&slack"))
    for unsafe, expected in cases:
        settings.SANDCORP_KIT = {
            **settings.SANDCORP_KIT,
            "SLACK": {**settings.SANDCORP_KIT["SLACK"], "RETURN_URL": unsafe},
        }
        sent = client.get(CALLBACK, {"state": "x"})["Location"]
        assert sent.startswith(expected) and sent.endswith("slack=error&reason=state_mismatch")


# --- 끊기 ---


def test_disconnect_keeps_the_row_and_cards_and_frees_the_team(
    hanbit: Tenant, dasom: Tenant, recorder: Recorder
) -> None:
    space = connect(hanbit)
    client = manager(hanbit)
    reply = client.post(DISCONNECT, headers=tenant_header(hanbit))
    assert reply.status_code == 200 and reply.json()["status"] == "disconnected"
    row = SlackInstallation.objects.get(pk=space.installation.pk)
    assert (row.status, row.live_team_id, row.live_tenant_id) == ("disconnected", None, None)
    assert row.disconnected_at == NOW and row.secret == ""
    with connection.cursor() as cursor:
        cursor.execute("SELECT bot_token FROM kit_slack_slackinstallation")
        assert TOKEN not in str(cursor.fetchone())
    assert _cards(hanbit, row) == 1  # 카드는 해제 줄에 묶인 채 남는다
    (event,) = _events("slack.disconnected")
    assert (event.tenant_id, event.target_id, event.actor_kind) == (hanbit.pk, row.pk, "user")
    # 해제 뒤: 서명된 단추는 연결된 줄이 없어 일을 쌓지 않는다.
    body = form_body(block_actions())
    assert post(body, signed(body)).status_code == 200
    assert not Outbox.objects.filter(topic="slack.interaction").exists()
    # 같은 team 의 새 연결은 새 줄 — 다른 테넌트도 가져갈 수 있다.
    fake.grant("c", TEAM, bot_token=NEW_TOKEN)
    state = start_install(manager(dasom), dasom)
    assert callback(manager(dasom, "x2"), code="c", state=state)[1]["reason"] == "state_mismatch"
    dasom_client = manager(dasom, "y")
    state = start_install(dasom_client, dasom)
    assert callback(dasom_client, code="c", state=state)[1] == {"slack": "connected"}
    assert sorted((r.tenant_id, r.status) for r in _rows()) == sorted(
        [(hanbit.pk, "disconnected"), (dasom.pk, "connected")]
    )


def test_the_same_tenant_reconnects_after_disconnect_as_a_new_row(
    hanbit: Tenant, recorder: Recorder
) -> None:
    old = connect(hanbit).installation
    client = manager(hanbit)
    assert client.post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 200
    assert _install(client, hanbit, team="T0009") == {"slack": "connected"}
    rows = _rows()
    assert len(rows) == 2 and old.pk in {r.pk for r in rows}
    assert {(r.team_id, r.status) for r in rows} == {(TEAM, "disconnected"), ("T0009", "connected")}


def test_disconnect_refusals(hanbit: Tenant, dasom: Tenant, recorder: Recorder) -> None:
    connect(hanbit)
    assert Client().post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 401
    assert (
        manager(hanbit, "r", "slack.read")
        .post(DISCONNECT, headers=tenant_header(hanbit))
        .status_code
        == 403
    )
    assert manager(hanbit, "b").post(DISCONNECT, headers=tenant_header(dasom)).status_code == 403
    # 다솜 관리자가 끊으려 해도 다솜엔 연결이 없다 — 한빛 줄은 그대로.
    assert manager(dasom).post(DISCONNECT, headers=tenant_header(dasom)).status_code == 404
    checked = Client(enforce_csrf_checks=True)
    checked.force_login(Membership.objects.filter(tenant=hanbit).first().user)  # type: ignore[union-attr]
    assert checked.post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 403
    assert SlackInstallation.objects.get().status == "connected"
    owner = manager(hanbit, "owner")
    assert owner.post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 200
    assert (
        owner.post(DISCONNECT, headers=tenant_header(hanbit)).status_code == 404
    )  # 두 번째는 없다


def test_the_service_checks_scope_and_tenant_itself(
    hanbit: Tenant, dasom: Tenant, recorder: Recorder
) -> None:
    connect(hanbit)

    def principal(tenant: Tenant, *scopes: str) -> Principal:
        return Principal(
            iss=SESSION_ISSUER,
            sub="9",
            kind="user",
            via="web",
            user_id="9",
            tenant_id=tenant.pk,
            scopes=frozenset(scopes),
        )

    with with_tenant(hanbit):
        with pytest.raises(NotPermitted) as denied:
            service.disconnect(principal(hanbit, "slack.read"))
        assert denied.value.code == "insufficient_scope"
        with pytest.raises(NotPermitted):  # 다른 테넌트에서 받은 주체
            service.disconnect(principal(dasom, "slack.manage"))
    with with_tenant(dasom), pytest.raises(NotFound) as none:
        service.disconnect(principal(dasom, "slack.manage"))
    assert none.value.code == "slack_not_connected"
    assert SlackInstallation.objects.get().status == "connected"


# --- 전이표·비밀 ---


def test_the_transition_table_matches_the_vector_and_ends_at_disconnected() -> None:
    assert INSTALLATIONS.as_table() == load("slack/transitions.json")
    assert INSTALLATIONS.problems() == []
    assert INSTALLATIONS.can("connected", "disconnect")
    assert not INSTALLATIONS.can("disconnected", "disconnect")
    assert set(SlackInstallation.Status.values) == set(INSTALLATIONS.kinds)


def test_no_secret_reaches_audit_security_or_errors(
    hanbit: Tenant, dasom: Tenant, recorder: Recorder
) -> None:
    connect(dasom)
    client = manager(hanbit)
    fake.grant("code-secret-1", TEAM, bot_token=NEW_TOKEN)
    state = start_install(client, hanbit)
    callback(client, code="code-secret-1", state=state)
    callback(client, code="code-secret-1", state=state)
    client.post(DISCONNECT, headers=tenant_header(hanbit))
    dump = repr(list(AuditEvent.objects.values()))
    nonce = state.split(".")[0]
    for secret in (NEW_TOKEN, TOKEN, "code-secret-1", state, nonce, state.split(".")[1]):
        assert secret not in dump
