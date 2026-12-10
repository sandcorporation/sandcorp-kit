"""입구 표(spec/modules/mailbox.md) — 칸마다 그 칸을 지키는 시험 이름, 공급자 호출 길 AST 검사,
관리 화면(admin)의 비밀 칸·테넌트·스코프.

표의 칸이 가리키는 시험은 파일에 실제로 있어야 한다(`ENTRANCES`). 이름이 바뀌거나 지워지면
이 시험이 깨져서 칸이 빈 채로 남지 않는다.
"""

from __future__ import annotations

import ast
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.contrib import admin
from django.contrib.messages.storage.cookie import CookieStorage
from django.core.management import call_command
from django.test import Client, RequestFactory

import sandcorp_kit.mailbox as mailbox_package
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mailbox.admin import ConnectionAdmin
from sandcorp_kit.mailbox.models import MailConnection
from sandcorp_kit.mailbox.testing import FakeProviders
from tests.mailbox.conftest import Sites
from tests.mailbox.flow import DASOM, HANBIT, connect
from tests.people import member

HERE = Path(__file__).parent
MAILBOX_DIR = Path(mailbox_package.__file__).parent

# 규칙(행) → 입구(열) → 그 칸을 지키는 시험(`파일::이름`, 여럿이면 목록). 「—」 칸은 적지 않는다.
ENTRANCES: dict[str, dict[str, list[str]]] = {
    "테넌트 일치": {
        "연결 목록": [
            "entrances::test_the_list_shows_only_the_context_tenants_lines_without_secrets"
        ],
        "OAuth 콜백(connect)": ["connect::test_callback_takes_the_tenant_from_the_state_only"],
        "콜백(reconnect·extend)": [
            "reconnect::test_state_of_one_tenant_cannot_write_a_line_of_another",
            "extend::test_start_extend_is_refused_for_the_wrong_caller_or_line",
        ],
        "ensure_access": ["errors::test_connection_of_another_tenant_makes_no_call"],
        "보내기·조회": [
            "send::test_other_tenants_connection_is_not_found",
            "read::test_reads_of_a_dead_or_foreign_line_make_no_call",
            "search::test_dead_or_foreign_lines_make_no_search_call",
        ],
        "끊기": ["reconnect::test_disconnect_service_is_tenant_scoped"],
        "관리 명령·admin": [
            "reconnect::test_disconnect_command_ends_the_line_of_that_tenant_only",
            "entrances::test_the_admin_shows_only_the_context_tenants_lines",
        ],
    },
    "state 결속": {
        "연결 목록": ["entrances::test_the_list_needs_mailbox_read"],
        "OAuth 콜백(connect)": [
            "connect::test_callback_rejects_wrong_signature",
            "connect::test_callback_rejects_reuse",
            "connect::test_callback_rejects_other_session_of_the_same_user",
            "connect::test_callback_rejects_other_user",
        ],
        "콜백(reconnect·extend)": [
            "reconnect::test_reconnect_state_is_bound_like_connect",
            "extend::test_extend_state_is_bound_once_to_session_person_and_a_live_line",
        ],
        "끊기": ["reconnect::test_disconnect_is_refused_for_the_wrong_caller_or_line"],
    },
    "계정 유일·같은 계정": {
        "OAuth 콜백(connect)": [
            "connect::test_account_connected_by_another_tenant_is_account_taken",
            "connect::test_account_already_connected_in_the_same_tenant",
        ],
        "콜백(reconnect·extend)": [
            "reconnect::test_another_account_is_refused_and_nothing_is_written",
            "extend::test_another_account_is_refused_and_nothing_is_written",
        ],
        "끊기": ["reconnect::test_disconnect_clears_tokens_and_frees_the_account"],
        "관리 명령·admin": ["entrances::test_the_admin_has_no_way_to_write_a_connection"],
    },
    "토큰 봉인": {
        "연결 목록": [
            "entrances::test_the_list_shows_only_the_context_tenants_lines_without_secrets"
        ],
        "OAuth 콜백(connect)": ["connect::test_callback_saves_connection_with_sealed_tokens"],
        "콜백(reconnect·extend)": [
            "reconnect::test_no_secret_reaches_audit_logs_or_outbox_on_reconnect_and_disconnect"
        ],
        "ensure_access": [
            "send::test_expired_access_token_is_refreshed_and_the_new_refresh_token_is_kept"
        ],
        "보내기·조회": [
            "secrets::test_secrets_do_not_leak_through_connect_refresh_and_send",
            "read::test_reads_leave_no_token_in_logs_audit_or_errors",
            "search::test_searches_and_replies_leave_no_token_behind",
        ],
        "끊기": ["reconnect::test_disconnect_clears_tokens_and_frees_the_account"],
        "관리 명령·admin": [
            "entrances::test_the_admin_shows_only_the_context_tenants_lines",
            "reconnect::test_status_lists_the_tenants_lines_without_tokens",
        ],
    },
    "갱신 잠금": {
        "콜백(reconnect·extend)": [
            "reconnect::test_same_account_writes_tokens_expiry_and_scopes_and_keeps_a_connected_line"
        ],
        "ensure_access": [
            "race::test_two_concurrent_refreshes_call_the_provider_once",
            "errors::test_a_copy_that_was_refreshed_elsewhere_is_reread_not_refreshed_again",
        ],
        "관리 명령·admin": ["read::test_poll_prints_heads_and_only_acks_when_asked"],
    },
    "오류 가름": {
        "OAuth 콜백(connect)": [
            "connect::test_user_cancel_is_cancelled",
            "connect::test_exchange_or_profile_failure_is_provider_error",
            "connect::test_missing_scope_is_scope_missing_and_token_is_dropped",
        ],
        "콜백(reconnect·extend)": ["reconnect::test_reconnect_failures_leave_the_line_alone"],
        "ensure_access": [
            "errors::test_refresh_refused_for_consent_marks_invalid_once_and_stops_calling"
        ],
        "보내기·조회": [
            "errors::test_busy_provider_on_send_is_transient_with_retry_after_and_keeps_state",
            "errors::test_other_4xx_is_rejected_and_keeps_state",
            "read::test_throttling_and_outages_are_transient_and_leave_the_state",
        ],
        "끊기": ["reconnect::test_google_revoke_failure_does_not_stop_the_disconnect"],
        "관리 명령·admin": ["read::test_poll_is_for_the_named_tenants_readable_lines_only"],
    },
    "돌아오는 질의": {
        "OAuth 콜백(connect)": [
            "return::test_a_successful_connect_names_the_intent_and_the_new_line",
            "return::test_an_account_held_by_another_tenant_never_shows_that_tenants_line",
            "return::test_a_same_tenant_duplicate_shows_no_line_either",
        ],
        "콜백(reconnect·extend)": [
            "return::test_reconnect_and_extend_name_their_line_on_success",
            "return::test_failures_after_the_check_still_carry_what_the_state_is_bound_to",
            "return::test_before_the_check_passes_nothing_of_the_state_is_shown",
        ],
    },
}


def _tests_of(stem: str) -> set[str]:
    tree = ast.parse((HERE / f"test_mailbox_{stem}.py").read_text(encoding="utf-8"))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }


def _cells() -> list[tuple[str, str, str]]:
    return [
        (rule, entrance, ref)
        for rule, row in ENTRANCES.items()
        for entrance, refs in row.items()
        for ref in refs
    ]


@pytest.mark.parametrize(("rule", "entrance", "ref"), _cells())
def test_every_cell_of_the_entrance_table_names_a_test_that_exists(
    rule: str, entrance: str, ref: str
) -> None:
    stem, _, name = ref.partition("::")
    assert name in _tests_of(stem), f"{rule} × {entrance}: {ref} 가 없다"


def test_the_table_has_the_seven_rules_and_every_entrance_is_covered_somewhere() -> None:
    assert list(ENTRANCES) == [
        "테넌트 일치",
        "state 결속",
        "계정 유일·같은 계정",
        "토큰 봉인",
        "갱신 잠금",
        "오류 가름",
        "돌아오는 질의",
    ]
    covered = {entrance for row in ENTRANCES.values() for entrance in row}
    assert covered == {
        "OAuth 콜백(connect)",
        "콜백(reconnect·extend)",
        "ensure_access",
        "보내기·조회",
        "끊기",
        "관리 명령·admin",
        "연결 목록",
    }


# --- 공급자 호출은 MailboxClient 한 곳 ---

# 어댑터를 아는 파일 — 이름표·어댑터 본체·Protocol·시험 이음매·가짜 서버·`MailboxClient`
ADAPTER_SIDE = {
    "client.py", "slots.py", "providers.py", "provider.py", "testing.py", "fake_server.py",
}  # fmt: skip
# 어댑터 메서드 이름(= `MailboxClient` 의 메서드) — `client` 별칭·`MailboxClient()` 만 부른다
PROVIDER_CALLS = {
    "authorize_url",
    "admin_consent_url",
    "exchange_code",
    "refresh",
    "revoke",
    "profile",
    "send_mime",
    "list_folders",
    "delta_page",
    "get_message",
    "find_dsn",
    "find_sent",
}
# 이 파일은 어댑터 클래스의 값(주소 상수·계정 구조)만 읽는다 — 호출은 위 AST 가 같이 본다
IMPORTS_ADAPTER_MODULES = {"checks.py"}


def _via_client(node: ast.expr) -> bool:
    if isinstance(node, ast.Call):
        func = node.func
        return isinstance(func, ast.Name) and func.id == "MailboxClient"
    return isinstance(node, ast.Name) and node.id in {"client", "_client"}


def _breaches(source: str, name: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in PROVIDER_CALLS | {"resolve"}
            and not _via_client(node.func.value)
        ):
            found.append(f"{name}:{node.lineno} .{node.func.attr}()")
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            in {
                "sandcorp_kit.mailbox.slots",
                "sandcorp_kit.mailbox.providers",
            }
            and name not in IMPORTS_ADAPTER_MODULES
        ):
            found.append(f"{name}:{node.lineno} import {node.module}")
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "sandcorp_kit.mailbox"
            and {"slots", "providers"} & {alias.name for alias in node.names}
            and name not in IMPORTS_ADAPTER_MODULES
        ):
            found.append(f"{name}:{node.lineno} import slots·providers")
    return found


def test_no_module_calls_the_provider_except_through_the_mailbox_client() -> None:
    found: list[str] = []
    for path in sorted(MAILBOX_DIR.rglob("*.py")):
        if path.name in ADAPTER_SIDE:
            continue
        found += _breaches(path.read_text(encoding="utf-8"), path.name)
    assert found == []


def test_the_ast_check_would_catch_a_direct_provider_call_or_slot_import() -> None:
    direct = "def f(provider):\n    provider.send_mime('microsoft', mime=b'')\n"
    assert _breaches(direct, "service.py") == ["service.py:2 .send_mime()"]
    resolved = "def f(slot):\n    slot.resolve().refresh('microsoft')\n"
    assert _breaches(resolved, "service.py") != []
    imported = "from sandcorp_kit.mailbox.slots import provider\n"
    assert _breaches(imported, "service.py") == ["service.py:1 import sandcorp_kit.mailbox.slots"]
    assert _breaches("client.refresh('microsoft')\n", "service.py") == []
    assert _breaches("MailboxClient().profile('microsoft', t)\n", "service.py") == []


def test_the_slot_is_resolved_in_exactly_one_file() -> None:
    holders = sorted(
        path.name
        for path in MAILBOX_DIR.rglob("*.py")
        if "provider_slot.resolve()" in path.read_text(encoding="utf-8")
    )
    assert holders == ["client.py"]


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

    key = f"adm_{name}_{tenant.slug}"
    role = Role.objects.create(tenant=tenant, key=key, name=key, scopes=sorted(scopes))
    who = member(tenant, f"{name}_{tenant.slug}")
    RoleAssignment.objects.create(membership=who, role=role)
    who.user.is_staff = who.user.is_superuser = True
    who.user.save()
    return who.user


def _lines(user: Any, tenant: Tenant) -> list[MailConnection]:
    with with_tenant(tenant):
        return list(ConnectionAdmin(MailConnection, _site()).get_queryset(_request(user)))


@pytest.fixture
def two_lines(sites: Sites, fakes: FakeProviders) -> Sites:
    """한빛에 adele, 다솜에 bob 이 연결된 상태."""
    owner = sites.staff("mailbox.manage", name="owner")
    connect(owner, fakes, "adele")
    other = sites.staff("mailbox.manage", tenant=sites.dasom, name="owner")
    connect(other, fakes, "bob", headers={"X-Tenant": "dasom"})
    return sites


def test_the_admin_shows_only_the_context_tenants_lines(two_lines: Sites) -> None:
    reader = _staff(two_lines.hanbit, "reader", "mailbox.read")
    other = _staff(two_lines.dasom, "reader", "mailbox.read")
    assert [row.address for row in _lines(reader, two_lines.hanbit)] == ["adele.vance@example.com"]
    assert [row.address for row in _lines(other, two_lines.dasom)] == [
        "bob@example.onmicrosoft.com"
    ]
    ma = ConnectionAdmin(MailConnection, _site())
    secret = {"refresh_token", "access_token", "cursors", "live_account_key"}
    assert secret <= set(ma.exclude or ())
    assert not secret & set(ma.list_display)
    with with_tenant(two_lines.hanbit):
        fields = ma.get_form(_request(reader), None).base_fields
        assert not secret & set(fields)
        token = MailConnection.objects.get().refresh_token
    assert token and token not in repr(ma.get_form(_request(reader), None).base_fields)


def test_the_admin_has_no_context_and_so_no_rows(two_lines: Sites) -> None:
    reader = _staff(two_lines.hanbit, "reader", "mailbox.read")
    ma = ConnectionAdmin(MailConnection, _site())
    assert list(ma.get_queryset(_request(reader))) == []


def test_the_admin_has_no_way_to_write_a_connection(two_lines: Sites) -> None:
    reader = _staff(two_lines.hanbit, "reader", "mailbox.read")
    nobody = _staff(two_lines.hanbit, "nobody", "other.read")
    ma = ConnectionAdmin(MailConnection, _site())
    with with_tenant(two_lines.hanbit):
        assert not ma.has_add_permission(_request(reader))
        assert not ma.has_change_permission(_request(reader))
        assert not ma.has_delete_permission(_request(reader))
        assert ma.has_view_permission(_request(reader))
        assert not ma.has_view_permission(_request(nobody))  # Django 권한이 있어도 스코프가 없다
        assert not ma.has_disconnect_permission(_request(reader))  # 읽기만으로는 끊기 없음
    assert ma.actions == ("disconnect_selected",)


def test_the_admin_disconnect_action_needs_mailbox_manage_and_runs_the_service(
    two_lines: Sites,
) -> None:
    reader = _staff(two_lines.hanbit, "reader", "mailbox.read")
    boss = _staff(two_lines.hanbit, "boss", "mailbox.read", "mailbox.manage")
    ma = ConnectionAdmin(MailConnection, _site())
    with with_tenant(two_lines.hanbit):
        rows = MailConnection.objects.all()
        with pytest.raises(NotPermitted):
            ma.disconnect_selected(_request(reader, method="post"), rows)
        assert MailConnection.objects.get().status == MailConnection.Status.CONNECTED
        assert ma.has_disconnect_permission(_request(boss))
        ma.disconnect_selected(_request(boss, method="post"), rows)
        ma.disconnect_selected(_request(boss, method="post"), rows)  # 두 번째는 경고만
        line = MailConnection.objects.get()
    assert line.status == MailConnection.Status.DISCONNECTED
    assert (line.refresh_token, line.access_token, line.live_account_key) == ("", "", None)
    assert AuditEvent.objects.filter(action="mailbox.disconnected").count() == 1


def test_an_admin_of_another_tenant_cannot_disconnect_this_tenants_line(two_lines: Sites) -> None:
    outsider = _staff(two_lines.dasom, "outsider", "mailbox.read", "mailbox.manage")
    ma = ConnectionAdmin(MailConnection, _site())
    with with_tenant(two_lines.hanbit):
        hanbit_pk = MailConnection.objects.get().pk
    with with_tenant(two_lines.dasom):
        # 문맥 테넌트가 다솜이라 목록에 한빛 줄이 없다 — 고른 줄이 비어 아무 일도 없다
        ma.disconnect_selected(
            _request(outsider, method="post"),
            ma.get_queryset(_request(outsider)).filter(pk=hanbit_pk),
        )
    with with_tenant(two_lines.hanbit):
        assert MailConnection.objects.get().status == MailConnection.Status.CONNECTED


def test_status_prints_no_token_and_nothing_is_written(two_lines: Sites) -> None:
    out = StringIO()
    with with_tenant(two_lines.hanbit):
        token = MailConnection.objects.get().refresh_token
    before = list(MailConnection.unscoped(reason="시험 확인").values_list("pk", "status"))
    call_command("kit_mailbox", "status", "--tenant", "hanbit", stdout=out)
    assert token not in out.getvalue()
    assert before == list(MailConnection.unscoped(reason="시험 확인").values_list("pk", "status"))


# --- 연결 목록 입구(GET /kit/mailbox/) ---

LIST = "/kit/mailbox/"


def test_the_list_shows_only_the_context_tenants_lines_without_secrets(two_lines: Sites) -> None:
    reader = two_lines.staff("mailbox.read", name="reader")
    answer = reader.get(LIST, headers=HANBIT)
    assert answer.status_code == 200
    (line,) = answer.json()["connections"]
    assert set(line) == {"id", "provider", "address", "status", "reason", "scopes"}
    assert (line["provider"], line["address"], line["status"]) == (
        "microsoft",
        "adele.vance@example.com",
        "connected",
    )
    assert "Mail.Send" in line["scopes"]
    with with_tenant(two_lines.hanbit):
        row = MailConnection.objects.get()
        assert line["id"] == row.pk
        secrets = [row.refresh_token, row.access_token, row.live_account_key]
    assert all(secret and secret not in answer.text for secret in secrets)
    assert "cursors" not in answer.text and "live_account_key" not in answer.text
    assert "bob@example" not in answer.text  # 다솜의 줄은 한빛 요청에 없다
    other = two_lines.staff("mailbox.read", tenant=two_lines.dasom, name="reader")
    (bob,) = other.get(LIST, headers=DASOM).json()["connections"]
    assert bob["address"] == "bob@example.onmicrosoft.com"


def test_the_list_needs_mailbox_read(two_lines: Sites) -> None:
    manager_only = two_lines.staff("mailbox.manage", name="manager_only")
    assert manager_only.get(LIST, headers=HANBIT).status_code == 403
    assert Client().get(LIST, headers=HANBIT).status_code == 401
