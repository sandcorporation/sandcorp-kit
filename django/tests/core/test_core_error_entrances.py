"""오류 규칙의 HTTP·CLI 입구(spec/modules/core.md 「오류 계약표」 — 입구).

설정 오류 정제 벡터 `core/config-errors.json` 과, 키트 뷰·CLI 입구의 성공·거부. 미들웨어 자체
거부·자원 서버·웹훅·`readyz`·줄 오류의 거부는 `core/compat/errors/direct.json`·`sheets-row.json`
(호환 벡터)이 맡는다.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterator

import pytest
from django.core.management import CommandError, call_command, get_commands, load_command_class
from django.http import Http404, HttpRequest, HttpResponse
from django.test import Client
from django.urls import path

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.commands import KitCommand
from sandcorp_kit.core.errors import Conflict, KitConfigError
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.core.test_vectors_core_compat_errors import MCP_RESOURCE, _NoArgs
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member
from tests.vectors import Case, cases, load

CONFIG = load("core/config-errors.json")
_RAISE: dict[str, BaseException] = {}


def _build(spec: Case) -> BaseException:
    module, _, name = spec["class"].rpartition(".")
    found = getattr(importlib.import_module(module), name)
    error = found(*spec["args"])
    assert isinstance(error, BaseException)
    return error


def _raising(request: HttpRequest) -> HttpResponse:
    raise _RAISE["error"]


def _ok(request: HttpRequest) -> HttpResponse:
    return HttpResponse("ok")


def _customer_404(request: HttpRequest) -> HttpResponse:
    raise Http404("고객 뷰")


urlpatterns = [
    path("raise", _raising),
    path("ok", _ok),
    path("customer-404", _customer_404),
]


class _Command(KitCommand):
    def handle(self, *args: object, **options: object) -> None:
        if "error" in _RAISE:
            raise _RAISE["error"]
        self.stdout.write("done")


@pytest.fixture
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False)
    yield seen
    kit_ops_alert.disconnect(receiver)
    _RAISE.clear()


def _logged(caplog: pytest.LogCaptureFixture, error: BaseException) -> bool:
    return any(
        type(error).__name__ in r.getMessage() and str(error) in r.getMessage()
        for r in caplog.records
        if r.name == "sandcorp_kit.ops"
    )


@pytest.mark.django_db
@pytest.mark.urls(__name__)
@pytest.mark.parametrize("case", cases(CONFIG, {"boundary", "raise"}))
def test_config_error_vector(
    case: Case, alerts: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    error = _RAISE["error"] = _build(case["raise"])
    caplog.set_level(logging.ERROR, logger="sandcorp_kit.ops")
    seen: dict[str, object]
    if case["boundary"] == "http":
        response = Client().get("/raise")
        seen = {"status": response.status_code, "body": response.json()}
        # 응답에는 클래스 이름도 원래 메시지도 없다.
        assert type(error).__name__ not in response.content.decode()
        assert str(error) not in response.content.decode() or case["expect"]["status"] < 500
    else:
        assert case["boundary"] == "cli"
        with pytest.raises(CommandError) as raised:
            call_command(_Command())
        seen = {"returncode": raised.value.returncode, "message": str(raised.value)}
    seen |= {"alerts": alerts, "logged": _logged(caplog, error)}
    assert seen == case["expect"]


# --- 성공 길: 같은 입구가 오류 없이 지나간다 ---


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_kit_view_success_passes_through(alerts: list[str]) -> None:
    response = Client().get("/ok")
    assert (response.status_code, response.content, alerts) == (200, b"ok", [])


@pytest.mark.django_db
@pytest.mark.urls(__name__)
def test_customer_django_404_is_left_to_django(alerts: list[str]) -> None:
    response = Client().get("/customer-404")
    assert response.status_code == 404
    assert response.get("Content-Type", "").startswith("text/html")
    assert alerts == []


def test_cli_success_passes_through(alerts: list[str]) -> None:
    out = call_command(_Command())
    assert out == "done\n" or out is None
    assert alerts == []


def test_cli_command_error_passes_unchanged(alerts: list[str]) -> None:
    _RAISE["error"] = CommandError("명령이 직접 올린 오류", returncode=3)
    with pytest.raises(CommandError) as raised:
        call_command(_Command())
    assert (raised.value.returncode, str(raised.value), alerts) == (3, "명령이 직접 올린 오류", [])


def _kit_commands() -> list[tuple[str, str]]:
    """설치된 앱 중 키트 패키지(`sandcorp_kit.*`)가 내는 관리 명령 전부 — 손 목록이 아니다."""
    return sorted(
        (name, app) for name, app in get_commands().items() if app.startswith("sandcorp_kit")
    )


def test_kit_command_scan_finds_commands() -> None:
    names = {name for name, _ in _kit_commands()}
    assert {"kit_ops", "kit_worker", "kit_jobs", "kit_outbox", "kit_events"} <= names


@pytest.mark.parametrize(("command", "app"), _kit_commands())
def test_every_kit_command_is_on_the_cli_boundary(command: str, app: str) -> None:
    assert isinstance(load_command_class(app, command), KitCommand)


def test_config_error_in_kit_command_is_exit_1(alerts: list[str]) -> None:
    _RAISE["error"] = KitConfigError("UNKNOWN 어댑터")
    with pytest.raises(CommandError) as raised:
        call_command(_Command())
    assert raised.value.returncode == 1
    assert alerts == ["cli"]


def test_conflict_in_kit_command_is_exit_1(alerts: list[str]) -> None:
    _RAISE["error"] = Conflict("이미 했다")
    with pytest.raises(CommandError) as raised:
        call_command(_Command())
    assert (raised.value.returncode, alerts) == (1, [])


# --- MCP 도구 실행 입구(Y03): 갈래 오류는 도구 결과, 설정 오류는 알림 + internal_error ---


def _mcp_call(token: str, error: BaseException | None) -> dict[str, object]:
    def handler(ctx: ToolContext, args: _NoArgs) -> object:
        if error is not None:
            raise error
        return {"ok": True}

    tool = Tool(
        name="t_entrance", description="e", scope="thing.read", args=_NoArgs, handler=handler
    )
    with TOOLS.override({tool.name: tool}):
        body = post(
            Client(),
            rpc("tools/call", {"name": "t_entrance", "arguments": {}}),
            token=token,
            **{"X-Tenant": "hanbit"},
        ).json()
    result = body["result"]
    assert isinstance(result, dict)
    return result


@pytest.fixture
def mcp_token(db: None) -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["thing.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read",))
    return kit_token(agent.user, app, hanbit, scope="thing.read", resource=MCP_RESOURCE)


def test_mcp_tool_success_passes_through(mcp_token: str, alerts: list[str]) -> None:
    result = _mcp_call(mcp_token, None)
    assert (result["isError"], result["structuredContent"], alerts) == (False, {"ok": True}, [])


def test_mcp_tool_conflict_is_tool_result(mcp_token: str, alerts: list[str]) -> None:
    result = _mcp_call(mcp_token, Conflict("이미 했다"))
    assert result["isError"] is True
    assert result["structuredContent"] == {
        "error": "conflict",
        "message": "이미 했다",
        "fields": {},
    }
    assert alerts == []


def test_mcp_tool_config_error_alerts_and_hides(mcp_token: str, alerts: list[str]) -> None:
    result = _mcp_call(mcp_token, KitConfigError("UNKNOWN 어댑터"))
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "internal_error"  # type: ignore[index]
    assert "UNKNOWN" not in str(result)
    assert alerts == ["mcp-tool"]


def test_mcp_tool_other_exception_is_internal_without_alert(
    mcp_token: str, alerts: list[str]
) -> None:
    result = _mcp_call(mcp_token, RuntimeError("비밀 문장"))
    assert result["structuredContent"]["error"] == "internal_error"  # type: ignore[index]
    assert "비밀 문장" not in str(result)
    assert alerts == []
