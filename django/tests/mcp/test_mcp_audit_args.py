"""MCP 호출 감사 인자 제한 `AUDIT_ARGS` · 읽기 도구 감사 `AUDIT_READ_TOOLS`(#127).

입구마다: `_audit` 를 부르는 길 전부 — 성공, 도구 오류 둘(일반 예외·설정 오류), 인자 거부,
`_failed`(키트 오류·확인 거부), 확인 발급 — 을 단일·배치 호출로. 어디에도 제한 밖 인자 값
원문이 없다.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, cast

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import Client, override_settings
from pydantic import BaseModel, SecretStr

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.mcp import conf
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.perm.models import Role, RoleAssignment
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member
from tests.shared_rows import shared_fixture

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
BATCH = {"MCP-Protocol-Version": "2025-03-26"}
SECRET_BODY = "아주-민감한-본문-원문"
SECRET_MEMO = "메모-원문-내용"


class _Args(BaseModel):
    title: str = ""
    note: str = ""
    tags: list[str] = []
    count: int = 0
    password: SecretStr = SecretStr("")


def _ok(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"title": args.title}


def _crash(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise RuntimeError("boom")


def _misconfigured(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise ImproperlyConfigured("설정이 틀렸다")


def _kit_error(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise NotFound("없다")


EFFECTS: list[str] = []


def _effect(ctx: ToolContext, args: _Args) -> dict[str, object]:
    EFFECTS.append(args.title)  # 부작용 — 실행됐는지 센다
    return {"title": args.title}


def _tool(
    name: str,
    handler: Callable[[ToolContext, _Args], dict[str, object]],
    *,
    read_only: bool = False,
    confirm: bool = False,
) -> Tool:
    return Tool(
        name=name,
        description=name,
        scope="thing.read",
        args=_Args,
        handler=handler,
        read_only=read_only,
        confirm=confirm,
    )


WRITE = _tool("t_write", _ok)
WRITE_EFFECT = _tool("t_effect", _effect)
WRITE_CRASH = _tool("t_write_crash", _crash)
WRITE_MISCONFIG = _tool("t_write_misconfig", _misconfigured)
WRITE_KIT_ERROR = _tool("t_write_kit_error", _kit_error)
CONFIRM = _tool("t_confirm", _ok, confirm=True)
READ = _tool("t_read", _ok, read_only=True)
READ_CRASH = _tool("t_read_crash", _crash, read_only=True)
READ_KIT_ERROR = _tool("t_read_kit_error", _kit_error, read_only=True)
ALL_TOOLS = [
    WRITE,
    WRITE_EFFECT,
    WRITE_CRASH,
    WRITE_MISCONFIG,
    WRITE_KIT_ERROR,
    CONFIRM,
    READ,
    READ_CRASH,
    READ_KIT_ERROR,
]
ADMIN = Tool(
    name="t_admin",
    description="a",
    scope="thing.admin",
    args=_Args,
    handler=_ok,
    read_only=True,
)


def _issue_token() -> str:
    """서명 키·테넌트·역할·OAuth 클라이언트·토큰을 모듈에서 한 번 만든다(`shared_rows.py`)."""
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["thing.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read", "thing.admin"))
    return kit_token(agent.user, app, hanbit, scope="thing.read thing.admin", resource=MCP)


token = shared_fixture(_issue_token, name="token")


@pytest.fixture(autouse=True)
def _tools() -> Iterator[None]:
    EFFECTS.clear()
    with TOOLS.override({t.name: t for t in [*ALL_TOOLS, ADMIN]}):
        yield


@pytest.fixture
def alerts() -> Iterator[list[str]]:
    seen: list[str] = []

    def receiver(sender: object, boundary: str, **_: object) -> None:
        seen.append(boundary)

    kit_ops_alert.connect(receiver, weak=False)
    yield seen
    kit_ops_alert.disconnect(receiver)


def _mcp(**section: object) -> override_settings:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["MCP"]).update(section)
    return override_settings(SANDCORP_KIT=kit)


def _call(name: str, arguments: dict[str, object] | None = None, id_: int = 1) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": arguments or {}}, id_)


def _post(token: str, body: object, **headers: str) -> Response:
    return post(Client(), body, token=token, **{"X-Tenant": "hanbit", **headers})


def _events(tool: str | None = None) -> list[AuditEvent]:
    found = AuditEvent.objects.filter(action="mcp.tool.called")
    return list(found if tool is None else found.filter(meta__tool=tool))


def _everything_stored() -> str:
    """감사·보안 기록 전부의 `meta`·`changes` 를 한 문자열로."""
    return str(list(AuditEvent.objects.values("action", "meta", "changes")))


def _args() -> dict[str, object]:
    return {
        "title": "제목",
        "note": SECRET_BODY,
        "tags": ["a", "b"],
        "count": 7,
        "password": "hunter2-secret",
    }


# ── AUDIT_ARGS ─────────────────────────────────────────────────────────────────


def test_only_listed_keys_keep_their_values(token: str) -> None:
    with _mcp(AUDIT_ARGS={"t_write": ["title"]}):
        _post(token, _call("t_write", _args()))
    (event,) = _events("t_write")
    assert event.meta["args"] == {
        "title": "제목",
        "note": {"len": len(SECRET_BODY)},
        "tags": {"len": 2},
        "count": {"len": 0},
        "password": "***",  # 이름이 `password` 인 값은 감사 계층이 어느 모양이든 가린다
    }
    assert SECRET_BODY not in _everything_stored() and "hunter2" not in _everything_stored()


def test_listed_secret_stays_masked(token: str) -> None:
    with _mcp(AUDIT_ARGS={"t_write": ["title", "password"]}):
        _post(token, _call("t_write", _args()))
    (event,) = _events("t_write")
    assert event.meta["args"]["password"] == "***"
    assert "hunter2" not in _everything_stored()


def test_star_entry_applies_to_tools_without_their_own(token: str) -> None:
    with _mcp(AUDIT_ARGS={"*": ["count"], "t_read": ["title"]}):
        _post(token, _call("t_write", _args()))
        _post(token, _call("t_read", _args()))
    write_args = _events("t_write")[0].meta["args"]
    assert write_args["count"] == 7 and write_args["title"] == {"len": 2}
    read_args = _events("t_read")[0].meta["args"]
    assert read_args["title"] == "제목" and read_args["count"] == {"len": 0}  # 도구 항목이 이긴다


def test_without_entries_args_are_stored_as_today(token: str) -> None:
    with _mcp(AUDIT_ARGS={"t_other": ["title"]}):  # 이 도구의 항목도 `*` 도 없다
        _post(token, _call("t_write", _args()))
    (event,) = _events("t_write")
    assert event.meta["args"]["note"] == SECRET_BODY
    assert event.meta["args"]["password"] == "***"  # 지금과 같다


def test_empty_list_hides_every_value(token: str) -> None:
    with _mcp(AUDIT_ARGS={"*": []}):
        _post(token, _call("t_write", _args()))
    (event,) = _events("t_write")
    args = {k: v for k, v in event.meta["args"].items() if k != "password"}
    assert args and all(isinstance(v, dict) and set(v) == {"len"} for v in args.values())


# 감사를 남기는 길마다 — 일반 예외·설정 오류·키트 오류·인자 거부·확인 발급·확인 거부
PATHS: list[tuple[str, dict[str, object], str]] = [
    ("t_write", {"note": SECRET_BODY}, "ok"),
    ("t_write_crash", {"note": SECRET_BODY}, "tool_error"),
    ("t_write_misconfig", {"note": SECRET_BODY}, "tool_error"),
    ("t_write_kit_error", {"note": SECRET_BODY}, "not_found"),
    ("t_write", {"note": SECRET_BODY, "count": "숫자가 아님"}, "invalid_args"),
    ("t_write", {"note": SECRET_BODY, "unknown_key": SECRET_MEMO}, "invalid_args"),
    ("t_confirm", {"note": SECRET_BODY}, "confirm_issued"),
    ("t_confirm", {"note": SECRET_BODY, "confirm_token": "garbage"}, "confirm_rejected"),
]


@pytest.mark.parametrize(("name", "arguments", "label"), PATHS, ids=[p[2] for p in PATHS])
def test_no_stored_record_has_unlisted_values_single_call(
    token: str, name: str, arguments: dict[str, object], label: str
) -> None:
    with _mcp(AUDIT_ARGS={"*": ["title"]}):
        _post(token, _call(name, arguments))
    assert len(_events(name)) == 1
    stored = _everything_stored()
    assert SECRET_BODY not in stored and SECRET_MEMO not in stored


def test_no_stored_record_has_unlisted_values_in_a_batch(token: str) -> None:
    calls = [_call(name, arguments, id_=i) for i, (name, arguments, _) in enumerate(PATHS, 1)]
    with _mcp(AUDIT_ARGS={"*": ["title"]}):
        response = _post(token, calls, **BATCH)
    assert response.status_code == 200 and len(response.json()) == len(PATHS)
    assert len(_events()) == len(PATHS)  # 호출마다 감사 1건
    stored = _everything_stored()
    assert SECRET_BODY not in stored and SECRET_MEMO not in stored


def test_invalid_args_never_show_values_even_for_listed_keys(token: str) -> None:
    with _mcp(AUDIT_ARGS={"*": ["note"]}):
        _post(token, _call("t_write", {"note": SECRET_BODY, "count": "x"}))
    (event,) = _events("t_write")
    assert event.meta["outcome"] == "invalid_args"
    assert event.meta["args"] == {
        "note": "***",
        "count": "***",
    }  # 검사 전 값은 목록에 있어도 안 남긴다


def test_confirm_preview_response_is_unchanged_but_audit_is_limited(token: str) -> None:
    with _mcp(AUDIT_ARGS={"*": ["title"]}):
        body = _post(token, _call("t_confirm", {"title": "제목", "note": SECRET_BODY})).json()
    # 응답(미리보기)은 호출자에게 가는 것이라 그대로이고, 감사에만 제한이 걸린다.
    assert body["result"]["structuredContent"]["preview"]["note"] == SECRET_BODY
    (event,) = _events("t_confirm")
    assert event.meta["outcome"] == "confirm_issued"
    assert SECRET_BODY not in _everything_stored()


# ── AUDIT_READ_TOOLS ───────────────────────────────────────────────────────────


def _recorded(token: str, tool: str, arguments: dict[str, object] | None = None) -> bool:
    before = len(_events(tool))
    _post(token, _call(tool, arguments))
    return len(_events(tool)) > before


@pytest.mark.parametrize(
    ("mode", "read_ok", "read_fail", "write_ok"),
    [("all", True, True, True), ("off", False, True, True), (0.0, False, True, True)],
)
def test_read_tool_audit_modes(
    token: str, mode: object, read_ok: bool, read_fail: bool, write_ok: bool
) -> None:
    with _mcp(AUDIT_READ_TOOLS=mode):
        assert _recorded(token, "t_read") is read_ok
        assert _recorded(token, "t_read_crash") is read_fail  # 도구 오류
        assert _recorded(token, "t_read_kit_error") is read_fail  # 키트 오류
        assert _recorded(token, "t_read", {"count": "x"}) is read_fail  # 인자 거부
        assert _recorded(token, "t_write") is write_ok


def test_default_records_read_tools_as_today(token: str) -> None:
    assert _recorded(token, "t_read") is True


@pytest.mark.parametrize(
    ("draw", "recorded"), [(0.0, True), (0.29, True), (0.3, False), (0.99, False)]
)
def test_ratio_samples_successful_reads_with_an_injectable_source(
    token: str, draw: float, recorded: bool
) -> None:
    with _mcp(AUDIT_READ_TOOLS=0.3), conf.use_random(lambda: draw):
        assert _recorded(token, "t_read") is recorded
        assert _recorded(token, "t_read_crash") is True  # 실패는 난수와 무관
        assert _recorded(token, "t_write") is True  # 쓰기는 대상이 아니다


def test_ratio_applies_per_call_in_a_batch(token: str) -> None:
    draws = iter([0.1, 0.9, 0.1])
    calls = [_call("t_read", id_=1), _call("t_read", id_=2), _call("t_read", id_=3)]
    with _mcp(AUDIT_READ_TOOLS=0.5), conf.use_random(lambda: next(draws)):
        _post(token, calls, **BATCH)
    assert len(_events("t_read")) == 2


def test_scope_denial_security_record_is_independent(token: str) -> None:
    other = Tenant.objects.create(slug="other", name="다른")
    with _mcp(AUDIT_READ_TOOLS="off"):
        # 이 도구의 스코프(thing.admin)를 토큰은 갖지만 역할이 없다 → 도구 오류(#394)
        response = _post(token, _call("t_admin"))
    assert response.status_code == 200
    assert response.json()["result"]["isError"] is True
    assert AuditEvent.objects.filter(action="thing.admin", kind="security").exists()
    assert not _events("t_admin")  # 거부는 호출 감사가 아니다(이전과 같다)
    assert other.pk  # (다른 테넌트는 만들기만 — 테넌트 격리 시험은 아래)


def test_audit_rows_stay_in_their_tenant(token: str) -> None:
    with _mcp(AUDIT_ARGS={"*": ["title"]}):
        _post(token, _call("t_write", {"title": "제목", "note": SECRET_BODY}))
    hanbit = Tenant.objects.get(slug="hanbit")
    (event,) = _events("t_write")
    assert str(event.tenant_id) == str(hanbit.pk)


# ── 검사를 건너뛴 런타임에서 값이 틀렸을 때 — 핸들러 전에 읽고 가장 좁게 닫는다 ──────────────

BAD_AUDIT_ARGS = {"t_effect": "title"}  # 문자열 하나(글자가 키로 읽힌다)
BAD_READ_TOOLS = "some"


def _narrow(title: str = "제목") -> dict[str, object]:
    return {"title": {"len": len(title)}, "password": "***"}


@pytest.mark.parametrize(
    "section",
    [{"AUDIT_ARGS": BAD_AUDIT_ARGS}, {"AUDIT_READ_TOOLS": BAD_READ_TOOLS}],
    ids=["audit_args", "audit_read_tools"],
)
def test_bad_audit_setting_still_runs_audits_and_alerts_once(
    token: str, alerts: list[str], section: dict[str, object]
) -> None:
    with _mcp(**section):
        response = _post(token, _call("t_effect", {"title": "제목", "password": "hunter2"}))
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is False and result["structuredContent"] == {"title": "제목"}
    assert EFFECTS == ["제목"]  # 쓰기는 한 번 실행됐다
    (event,) = _events("t_effect")  # 감사는 빠지지 않는다
    assert event.meta["outcome"] == "ok"
    assert alerts == ["mcp-tool"]
    assert "hunter2" not in _everything_stored()


def test_bad_audit_args_narrows_every_key_to_its_size(token: str, alerts: list[str]) -> None:
    with _mcp(AUDIT_ARGS=BAD_AUDIT_ARGS):
        _post(token, _call("t_effect", {"title": "제목", "note": SECRET_BODY, "tags": ["a"]}))
    (event,) = _events("t_effect")
    assert event.meta["args"]["title"] == {"len": 2}  # 목록에 있었어도 값은 안 남긴다
    assert event.meta["args"]["note"] == {"len": len(SECRET_BODY)}
    assert event.meta["args"]["tags"] == {"len": 1}
    assert SECRET_BODY not in _everything_stored()
    assert alerts == ["mcp-tool"]


def test_bad_audit_read_tools_records_every_read_call(token: str, alerts: list[str]) -> None:
    with _mcp(AUDIT_READ_TOOLS=BAD_READ_TOOLS):
        response = _post(token, _call("t_read", {"title": "제목"}))
    assert response.json()["result"]["isError"] is False
    (event,) = _events("t_read")  # 줄이지 않고 전부 남긴다
    assert event.meta["outcome"] == "ok"
    assert alerts == ["mcp-tool"]


def test_bad_audit_setting_in_a_batch_keeps_earlier_results_and_audits(
    token: str, alerts: list[str]
) -> None:
    calls = [_call("t_effect", {"title": "하나"}, 1), _call("t_effect", {"title": "둘"}, 2)]
    with _mcp(AUDIT_ARGS=BAD_AUDIT_ARGS, AUDIT_READ_TOOLS=BAD_READ_TOOLS):
        response = _post(token, calls, **BATCH)
    assert response.status_code == 200
    body = {item["id"]: item["result"] for item in response.json()}
    assert body[1]["structuredContent"] == {"title": "하나"}
    assert body[2]["structuredContent"] == {"title": "둘"}
    assert EFFECTS == ["하나", "둘"]
    assert len(_events("t_effect")) == 2
    assert alerts == ["mcp-tool"] * 4  # 호출마다, 틀린 설정마다 1건


def test_good_settings_send_no_audit_alert(token: str, alerts: list[str]) -> None:
    with _mcp(AUDIT_ARGS={"t_effect": ["title"]}, AUDIT_READ_TOOLS="all"):
        _post(token, _call("t_effect", {"title": "제목"}))
    assert alerts == []


# ── 설정 검사 ──────────────────────────────────────────────────────────────────


def _ids(**section: object) -> set[str | None]:
    with _mcp(**section):
        return {m.id for m in run_checks(include_deployment_checks=False)}


@pytest.mark.parametrize(
    "bad", ["title", ["title"], {"t": "title"}, {"t": [1]}, {"": ["a"]}, {3: ["a"]}, 5]
)
def test_bad_audit_args_is_a_check_error(bad: object) -> None:
    assert "kit_mcp.E001" in _ids(AUDIT_ARGS=bad)
    with _mcp(AUDIT_ARGS=bad), pytest.raises(ImproperlyConfigured):
        conf.audit_args()


@pytest.mark.parametrize("bad", ["some", "ALL", -0.1, 1.5, True, [0.5], None])
def test_bad_audit_read_tools_is_a_check_error(bad: object) -> None:
    section = {"AUDIT_READ_TOOLS": bad}
    if bad is None:  # 키가 없는 것과 같다 — 오류 아님
        assert "kit_mcp.E002" not in _ids(**section)
        return
    assert "kit_mcp.E002" in _ids(**section)
    with _mcp(**section), pytest.raises(ImproperlyConfigured):
        conf.audit_read_tools()


def test_audit_args_tool_name_missing_from_the_registry_warns() -> None:
    with _mcp(AUDIT_ARGS={"t_write": ["title"], "t_wrtie": ["title"], "*": []}):
        warnings = [
            m for m in run_checks(include_deployment_checks=False) if m.id == "kit_mcp.W001"
        ]
    (warning,) = warnings  # `*` 와 등록된 이름은 경고 아님
    assert "t_wrtie" in warning.msg
    assert "kit_mcp.W001" not in _ids(AUDIT_ARGS={"t_write": ["title"], "*": ["a"]})
    assert "kit_mcp.W001" not in _ids()


def test_bad_audit_args_gives_only_the_error_not_the_name_warning() -> None:
    found = _ids(AUDIT_ARGS="t_nothing")
    assert "kit_mcp.E001" in found and "kit_mcp.W001" not in found


def test_good_settings_pass_the_checks() -> None:
    found = _ids(AUDIT_ARGS={"*": ["a"], "t": []}, AUDIT_READ_TOOLS=0.25)
    assert not {"kit_mcp.E001", "kit_mcp.E002"} & found
    for good in ("all", "off", 0, 1, 0.5):
        assert "kit_mcp.E002" not in _ids(AUDIT_READ_TOOLS=good)
