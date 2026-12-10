"""입구 표(spec/modules/slack.md) — 규칙 × 입구 성공·거부 한 표와 `SlackClient` 밖 어댑터 호출 검사.

서명 입구(interactivity·Events)는 서명이 틀리거나 없거나 낡으면 거부하고, 맞는 서명이면
`X-Tenant` 를 무시한 채 본문 team 으로 테넌트를 정한다. 관리 입구(admin·`kit_slack`
명령)는 스코프·테넌트를 본다.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping
from io import StringIO
from pathlib import Path
from typing import Any, cast

import pytest
from django.contrib import admin
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.management import CommandError, call_command
from django.test import RequestFactory
from django.test import override_settings as django_override

import sandcorp_kit.slack as slack_package
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.slack import fake
from sandcorp_kit.slack.admin import CardAdmin, InstallationAdmin
from sandcorp_kit.slack.models import SlackCard, SlackInstallation
from tests.people import member
from tests.slack_helpers import (
    TOKEN,
    TS,
    Workspace,
    block_actions,
    event_body,
    form_body,
    post,
    post_events,
    signed,
)

pytestmark = pytest.mark.django_db

SLACK_DIR = Path(slack_package.__file__).parent
ADAPTER_CALLS = {
    "post_message",
    "update_message",
    "post_ephemeral",
    "users_info",
    "bot_channels",
    "oauth_access",
    "auth_revoke",
    "respond",
    "authorize_url",
}
# 어댑터를 직접 아는 파일 — 어댑터 본체·Protocol·이름표·`SlackClient` 한 곳
ADAPTER_SIDE = {"client.py", "web_api.py", "fake.py", "api.py", "slots.py"}


# --- SlackClient 밖의 어댑터 호출 AST 검사 ---


def _client_receiver(node: ast.expr) -> bool:
    """`SlackClient(...)` 호출 결과 또는 모듈 별칭 `client`(`client.authorize_url(...)`)."""
    if isinstance(node, ast.Call):
        func = node.func
        return isinstance(func, ast.Name) and func.id == "SlackClient"
    return isinstance(node, ast.Name) and node.id == "client"


def test_no_module_calls_the_adapter_except_through_slack_client() -> None:
    found: list[str] = []
    for path in sorted(SLACK_DIR.glob("*.py")):
        if path.name in ADAPTER_SIDE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ADAPTER_CALLS
                and not _client_receiver(node.func.value)
            ):
                found.append(f"{path.name}:{node.lineno} .{node.func.attr}()")
            if isinstance(node, ast.ImportFrom) and node.module == "sandcorp_kit.slack":
                names = {alias.name for alias in node.names}
                if "slots" in names and path.name != "checks.py":
                    found.append(f"{path.name}:{node.lineno} import slots")
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "sandcorp_kit.slack.slots"
                and path.name != "checks.py"
            ):
                found.append(f"{path.name}:{node.lineno} import slots")
    assert found == []


def test_the_ast_check_would_catch_a_direct_adapter_call() -> None:
    bad = ast.parse("def f(api):\n    api.post_message('t', 'c', 'x')\n")
    call = next(n for n in ast.walk(bad) if isinstance(n, ast.Call))
    assert isinstance(call.func, ast.Attribute)
    assert call.func.attr in ADAPTER_CALLS and not _client_receiver(call.func.value)


# --- 서명 입구 × 서명·테넌트 결정 ---


def _signed_interactivity(extra: dict[str, str]) -> Any:
    body = form_body(block_actions())
    return post(body, {**signed(body), **extra})


def _signed_events(extra: dict[str, str]) -> Any:
    body = event_body()
    return post_events(body, {**signed(body), **extra})


def _unsigned_interactivity(headers: dict[str, str]) -> Any:
    return post(form_body(block_actions()), headers)


def _unsigned_events(headers: dict[str, str]) -> Any:
    return post_events(event_body(), headers)


ENTRANCES = {
    "interactivity": (_unsigned_interactivity, _signed_interactivity),
    "events": (_unsigned_events, _signed_events),
}
BAD_HEADERS: dict[str, Callable[[bytes], dict[str, str]]] = {
    "wrong_signature": lambda body: signed(body, signature="v0=" + "0" * 64),
    "no_headers": lambda body: {},
    "stale_timestamp": lambda body: signed(body, ts=str(int(TS) - 301)),
}


def _body_of(name: str) -> bytes:
    return form_body(block_actions()) if name == "interactivity" else event_body()


@pytest.mark.parametrize("entrance", sorted(ENTRANCES))
@pytest.mark.parametrize("bad", sorted(BAD_HEADERS))
def test_a_bad_signature_is_refused_and_nothing_is_decided(
    space: Workspace, entrance: str, bad: str
) -> None:
    unsigned, _ = ENTRANCES[entrance]
    reply = unsigned(BAD_HEADERS[bad](_body_of(entrance)))
    assert reply.status_code in (400, 401)
    assert Outbox.objects.filter(topic="slack.interaction").count() == 0
    space.installation.refresh_from_db()
    assert space.installation.status == SlackInstallation.Status.CONNECTED


def _forged_header(dasom: Tenant) -> dict[str, str]:
    return {"X-Tenant": dasom.slug}  # 존재하는 다른 테넌트로 위조


@pytest.mark.parametrize("entrance", sorted(ENTRANCES))
@pytest.mark.parametrize("bad", ["wrong_signature", "no_headers", "stale_timestamp"])
def test_a_security_record_before_the_signature_is_known_belongs_to_no_tenant(
    space: Workspace, dasom: Tenant, entrance: str, bad: str
) -> None:
    unsigned, _ = ENTRANCES[entrance]
    headers = {**BAD_HEADERS[bad](_body_of(entrance)), **_forged_header(dasom)}
    assert unsigned(headers).status_code in (400, 401)
    events = list(AuditEvent.objects.filter(action="slack.signature"))
    assert len(events) == 1 and events[0].tenant_id is None
    assert not AuditEvent.objects.filter(tenant=dasom).exists()


@pytest.mark.parametrize("entrance", sorted(ENTRANCES))
def test_an_unknown_team_record_belongs_to_no_tenant_even_with_a_forged_header(
    space: Workspace, dasom: Tenant, entrance: str
) -> None:
    if entrance == "interactivity":
        body = form_body(block_actions(team="T9999"))
        reply = post(body, {**signed(body), **_forged_header(dasom)})
    else:
        body = event_body(team="T9999")
        reply = post_events(body, {**signed(body), **_forged_header(dasom)})
    assert reply.status_code == 200
    events = list(AuditEvent.objects.filter(action="slack.unknown_team"))
    assert len(events) == 1 and events[0].tenant_id is None
    assert not AuditEvent.objects.filter(tenant=dasom).exists()


@pytest.mark.parametrize("entrance", sorted(ENTRANCES))
def test_a_good_signature_decides_the_tenant_from_the_body_not_the_header(
    space: Workspace, dasom: Tenant, entrance: str
) -> None:
    _, good = ENTRANCES[entrance]
    reply = good({"X-Tenant": dasom.slug})  # 존재하는 다른 테넌트로 위조
    assert reply.status_code == 200
    if entrance == "interactivity":
        rows = list(Outbox.objects.filter(topic="slack.interaction"))
        assert [row.tenant_id for row in rows] == [space.tenant.pk]
    else:
        space.installation.refresh_from_db()
        assert space.installation.status == SlackInstallation.Status.NEEDS_RECONNECT
    assert not SlackInstallation.objects.filter(tenant=dasom).exists()


# --- admin 입구 ---


def _site() -> admin.AdminSite:
    site = admin.AdminSite()
    site.each_context = lambda request: {}  # type: ignore[method-assign]
    return site


def _request(user: Any, *, method: str = "get") -> Any:
    request = getattr(RequestFactory(), method)("/")
    request.user = user
    request._messages = CookieStorage(request)
    request._dont_enforce_csrf_checks = True
    return request


def _staff(tenant: Tenant, name: str, *scopes: str) -> Any:
    from sandcorp_kit.perm.models import Role, RoleAssignment

    key = f"adm_{name}"
    role = Role.objects.create(tenant=tenant, key=key, name=key, scopes=sorted(scopes))
    who = member(tenant, name)
    RoleAssignment.objects.create(membership=who, role=role)
    who.user.is_staff = who.user.is_superuser = True
    who.user.save()
    return who.user


def _installs(user: Any, tenant: Tenant) -> list[SlackInstallation]:
    with with_tenant(tenant):
        found = InstallationAdmin(SlackInstallation, _site()).get_queryset(_request(user))
        return list(found)


def test_the_admin_shows_only_the_context_tenants_installation_and_never_the_token(
    space: Workspace, dasom: Tenant
) -> None:
    fake.workspace("xoxb-other", "T0002", channels=())
    with with_tenant(dasom):
        from sandcorp_kit.slack import service

        service.store_installation(dasom, team_id="T0002", bot_token="xoxb-other")
    reader = _staff(space.tenant, "reader", "slack.read")
    assert [row.team_id for row in _installs(reader, space.tenant)] == ["T0001"]
    assert [row.team_id for row in _installs(reader, dasom)] == ["T0002"]
    ma = InstallationAdmin(SlackInstallation, _site())
    assert "bot_token" in ma.exclude and "bot_token" not in ma.list_display
    assert TOKEN not in repr(ma.get_form(_request(reader), None).base_fields)


def test_the_admin_is_read_only_with_one_action_and_a_scope_on_top_of_django_permissions(
    space: Workspace,
) -> None:
    reader = _staff(space.tenant, "reader", "slack.read")
    nobody = _staff(space.tenant, "nobody", "other.read")
    ma = InstallationAdmin(SlackInstallation, _site())
    cards = CardAdmin(SlackCard, _site())
    with with_tenant(space.tenant):
        assert not ma.has_add_permission(_request(reader))
        assert not ma.has_change_permission(_request(reader))
        assert not ma.has_delete_permission(_request(reader))
        assert ma.has_view_permission(_request(reader))
        assert cards.has_view_permission(_request(reader))
        assert not ma.has_view_permission(_request(nobody))
        assert not cards.has_view_permission(_request(nobody))
        assert not ma.has_disconnect_permission(_request(reader))  # 읽기만으로는 끊기 없음
    assert ma.actions == ("disconnect_selected",)


def test_the_admin_disconnect_action_needs_slack_manage_and_runs_the_service(
    space: Workspace,
) -> None:
    reader = _staff(space.tenant, "reader", "slack.read")
    boss = _staff(space.tenant, "boss", "slack.read", "slack.manage")
    ma = InstallationAdmin(SlackInstallation, _site())
    rows = SlackInstallation.objects.filter(pk=space.installation.pk)
    with with_tenant(space.tenant):
        with pytest.raises(NotPermitted):
            ma.disconnect_selected(_request(reader, method="post"), rows)
        space.installation.refresh_from_db()
        assert space.installation.status == SlackInstallation.Status.CONNECTED
        assert ma.has_disconnect_permission(_request(boss))
        ma.disconnect_selected(_request(boss, method="post"), rows)
        # 두 번째는 연결된 설치가 없다 — 경고만 하고 조용히 끝난다
        ma.disconnect_selected(_request(boss, method="post"), rows)
    space.installation.refresh_from_db()
    assert space.installation.status == SlackInstallation.Status.DISCONNECTED
    assert space.installation.bot_token == "" and space.installation.live_team_id is None


def test_an_admin_of_another_tenant_cannot_disconnect_this_tenants_installation(
    space: Workspace, dasom: Tenant
) -> None:
    outsider = _staff(dasom, "outsider", "slack.read", "slack.manage")
    ma = InstallationAdmin(SlackInstallation, _site())
    with with_tenant(dasom):
        # 문맥 테넌트가 dasom 이라 목록에 한빛 줄이 없다 — 고른 줄이 비어 아무 일도 없다
        ma.disconnect_selected(
            _request(outsider, method="post"),
            ma.get_queryset(_request(outsider)).filter(pk=space.installation.pk),
        )
    space.installation.refresh_from_db()
    assert space.installation.status == SlackInstallation.Status.CONNECTED


# --- 관리 명령 입구 ---


def _run(*args: str) -> str:
    out = StringIO()
    call_command("kit_slack", *args, stdout=out)
    return out.getvalue()


def test_the_status_command_reads_only_and_never_prints_the_token(space: Workspace) -> None:
    before = SlackInstallation.objects.values_list("status", "id")
    text = _run("status")
    assert "hanbit T0001 connected" in text
    assert TOKEN not in text
    assert list(SlackInstallation.objects.values_list("status", "id")) == list(before)
    assert _run("status", "--tenant", "nobody") == ""


def test_the_disconnect_command_takes_the_tenant_from_its_argument(
    space: Workspace, dasom: Tenant
) -> None:
    with pytest.raises(CommandError):
        _run("disconnect", "--tenant", "dasom")  # dasom 에는 설치가 없다
    space.installation.refresh_from_db()
    assert space.installation.status == SlackInstallation.Status.CONNECTED
    with pytest.raises(CommandError):
        _run("disconnect", "--tenant", "nope")
    assert "연결을 끊었다" in _run("disconnect", "--tenant", "hanbit")
    space.installation.refresh_from_db()
    assert space.installation.status == SlackInstallation.Status.DISCONNECTED
    with pytest.raises(CommandError):
        _run("disconnect", "--tenant", "hanbit")  # 두 번째


# --- 설정 점검 ---

from django.core.checks import run_checks  # noqa: E402

from sandcorp_kit.core.conf import kit_settings  # noqa: E402


def _ids() -> list[str]:
    return [str(m.id) for m in run_checks() if str(m.id).startswith("kit_slack")]


def _base() -> dict[str, Any]:
    return dict(cast(Mapping[str, Any], kit_settings()))


def _with(**changes: object) -> Any:
    base = _base()
    base.update(changes)
    return django_override(SANDCORP_KIT=base)


def test_a_complete_setup_has_no_slack_errors() -> None:
    assert _ids() == []


@pytest.mark.parametrize("missing", ["SIGNING_SECRET", "REDIRECT_URI"])
def test_e001_names_a_missing_required_setting(missing: str) -> None:
    section = {k: v for k, v in dict(_base()["SLACK"]).items() if k != missing}
    with _with(SLACK=section):
        assert _ids() == ["kit_slack.E001"]


def test_e002_looks_at_the_one_account_place_for_the_client_id_and_secret() -> None:
    slot = {"slack.api": "http"}
    ok = {
        "slack.api": {
            "http": {
                "default": {
                    "ID": "A0APP",
                    "OPTIONS": {"CLIENT_ID": "111.222", "CLIENT_SECRET": "s"},
                }
            }
        }
    }
    with _with(SLOTS={**dict(_base().get("SLOTS", {})), **slot}, ADAPTERS=ok):
        assert _ids() == []
    bare = {"slack.api": {"http": {"default": {"ID": "A0APP", "OPTIONS": {"CLIENT_ID": "1"}}}}}
    with _with(SLOTS={**dict(_base().get("SLOTS", {})), **slot}, ADAPTERS=bare):
        assert _ids() == ["kit_slack.E002"]
    with _with(SLOTS={**dict(_base().get("SLOTS", {})), **slot}, ADAPTERS={}):
        assert _ids() == ["kit_slack.E002", "kit_slack.E002"]
