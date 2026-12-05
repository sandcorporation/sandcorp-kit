"""MCP 호출 감사 대체 자리 `MCP["CALL_AUDIT"]`(#131).

입구마다 같은 표: 키트가 `mcp.tool.called` 를 쓰던 길 전부(성공·인자 거부·도구 오류 둘·키트 오류·
확인 거부·확인 발급·승인 큐 제안)와 스코프 거부를, 읽기·쓰기 도구 모두, 단일·배치로 돈다.
`#127` 의 규칙을 물려받는다: `begin` 에 가는 인자는 `AUDIT_ARGS` 제한을 거친 사본이고(제한 밖 값
원문 없음), 대체 훅이 예외를 던져도 도구 결과가 바뀌지 않으며 호출이 감사에서 빠지지 않는다.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING

import pytest
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from pydantic import BaseModel, SecretStr

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.mcp import protocol
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests import mcp_call_audit_module
from tests.mcp_call_audit import AUDITOR, BROKEN, CANARY, MODULE_AUDITOR, RECORDER
from tests.mcp_helpers import ENTRY_PATH, app_mcp, rpc, send_as

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BATCH = {"MCP-Protocol-Version": "2025-03-26"}
SECRET_BODY = "아주-민감한-본문-원문-b71"
SECRET_PW = "비밀번호-원문-c42"
EFFECTS: list[str] = []


class _Args(BaseModel):
    title: str = ""
    note: str = ""
    count: int = 0
    password: SecretStr = SecretStr("")


def _ok(ctx: ToolContext, args: _Args) -> dict[str, object]:
    EFFECTS.append(args.title)
    ctx.state["handler_ran"] = True
    ctx.state["saw_begin"] = ctx.state.get("begin_ran")  # begin 이 적은 값을 처리기가 읽는다
    return {"title": args.title}


def _crash(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise RuntimeError("boom")


def _misconfigured(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise ImproperlyConfigured("설정이 틀렸다")


def _kit_error(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise NotFound("없다")


def _tool(
    name: str,
    handler: Callable[[ToolContext, _Args], dict[str, object]] = _ok,
    *,
    read_only: bool,
    scope: str = "thing.write",
    confirm: bool | str = False,
) -> Tool:
    return Tool(
        name=name,
        description=name,
        scope=scope,
        args=_Args,
        handler=handler,
        read_only=read_only,
        confirm=confirm,  # type: ignore[arg-type]
    )


def _tools(kind: str) -> dict[str, Tool]:
    """`kind` 는 `read`·`write` — 같은 길을 읽기·쓰기 도구로 모두 돈다."""
    ro = kind == "read"
    made = [
        _tool(f"{kind}_ok", read_only=ro),
        _tool(f"{kind}_crash", _crash, read_only=ro),
        _tool(f"{kind}_misconfig", _misconfigured, read_only=ro),
        _tool(f"{kind}_kit_error", _kit_error, read_only=ro),
        _tool(f"{kind}_confirm", read_only=ro, confirm=True),
        _tool(f"{kind}_app", read_only=ro, confirm="app"),
        _tool(f"{kind}_forbidden", read_only=ro, scope="thing.admin"),
    ]
    made.append(
        Tool(
            name=f"{kind}_propose",
            description="p",
            scope="thing.write",
            args=_Args,
            handler=_ok,
            read_only=ro,
            approval="human",
            action="thing.write",
        )
    )
    return {t.name: t for t in made}


@pytest.fixture(autouse=True)
def setup(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    EFFECTS.clear()
    RECORDER.reset()
    Tenant.objects.create(slug="hanbit", name="한빛")
    monkeypatch.setattr(
        protocol, "_propose", lambda entry, ctx, parsed: {"status": "pending_approval"}
    )
    with TOOLS.override({**_tools("read"), **_tools("write")}):
        yield


def _call(
    name: str, arguments: Mapping[str, object] | None = None, id_: int = 1
) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": arguments or {}}, id_)


def _rows() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action="mcp.tool.called").order_by("id"))


def _send(entry: str, body: object, **headers: str) -> Response:
    return send_as(entry, body, "thing.read thing.write", **headers)


# (도구 접미, 인자, 기대 outcome, 기대 code, 기대 stage) — `_audit` 를 부르던 길과 스코프 거부
PATHS = [
    ("ok", {"title": "a"}, "ok", None, "call"),
    ("ok", {"count": "x"}, "invalid_args", "invalid_args", "call"),  # 인자 거부
    ("crash", {}, "tool_error", "internal_error", "call"),  # 도구 오류(일반 예외)
    ("misconfig", {}, "tool_error", "internal_error", "call"),  # 도구 오류(설정 오류)
    ("kit_error", {}, "tool_error", "not_found", "call"),  # `_failed`(키트 오류)
    ("confirm", {}, "confirm_issued", None, "preview"),  # 확인 발급
    ("confirm", {"confirm_token": "x.y"}, "denied", "invalid_confirm_token", "call"),  # 확인 거부
    ("app", {"confirm_token": "t-1"}, "ok", None, "call"),
    ("propose", {"title": "p"}, "pending_approval", None, "propose"),  # 승인 큐 제안
    ("forbidden", {}, "denied", "insufficient_scope", "call"),  # 스코프 거부
]


@pytest.mark.parametrize("kind", ["read", "write"])
@pytest.mark.parametrize(("suffix", "arguments", "outcome", "code", "stage"), PATHS)
def test_every_path_calls_begin_and_finish_and_writes_no_kit_row(
    mcp_entry: str,
    kind: str,
    suffix: str,
    arguments: dict[str, object],
    outcome: str,
    code: str | None,
    stage: str,
) -> None:
    name = f"{kind}_{suffix}"
    with app_mcp(CALL_AUDIT=AUDITOR):
        response = _send(mcp_entry, _call(name, arguments))
    assert [b.tool for b in RECORDER.begun] == [name]
    assert [(f.outcome, f.code) for f in RECORDER.finished] == [(outcome, code)]
    assert RECORDER.begun[0].stage == stage
    assert RECORDER.finished[0].handle == {"n": 1, "tool": name}
    assert _rows() == []  # 키트 CHANGE 행이 0행 — 읽기·쓰기 도구 모두
    if suffix == "forbidden":
        assert response.status_code == 403
        assert AuditEvent.objects.filter(kind="security", action="thing.admin").count() == 1


@pytest.mark.parametrize("kind", ["read", "write"])
@pytest.mark.parametrize(("suffix", "arguments", "outcome", "code", "stage"), PATHS)
def test_responses_match_the_kit_audit_run(
    mcp_entry: str,
    kind: str,
    suffix: str,
    arguments: dict[str, object],
    outcome: str,
    code: str | None,
    stage: str,
) -> None:
    """대체 훅이 켜져도 도구 결과·상태 코드는 키트 감사일 때와 같다(확인 토큰·만료만 다르다)."""
    name = f"{kind}_{suffix}"
    with app_mcp():
        plain = _send(mcp_entry, _call(name, arguments))
    plain_rows = len(_rows())
    with app_mcp(CALL_AUDIT=AUDITOR):
        hooked = _send(mcp_entry, _call(name, arguments))
    assert hooked.status_code == plain.status_code

    def body(response: Response) -> object:
        data = json.loads(response.content)
        if suffix == "confirm" and "result" in data:
            data["result"]["structuredContent"].pop("confirm_token", None)
            data["result"]["structuredContent"].pop("expires_at", None)
            data["result"]["content"] = None
        return data

    assert body(hooked) == body(plain)
    assert plain_rows == (
        0 if suffix == "forbidden" else 1
    )  # 키트 감사에서는 이 길이 한 줄을 남겼다


def test_batch_pairs_begin_with_finish_and_state_is_per_call(mcp_entry: str) -> None:
    batch = [_call("write_ok", {"title": "1"}, 1), _call("write_ok", {"title": "2"}, 2)]
    with app_mcp(CALL_AUDIT=AUDITOR):
        first, second = _send(mcp_entry, batch, **BATCH).json()
    assert first["result"]["isError"] is False
    assert [b.state_at_begin for b in RECORDER.begun] == [{}, {}]  # 앞 호출의 state 가 새지 않는다
    assert [f.state_at_finish for f in RECORDER.finished] == [
        {"begin_ran": True, "handler_ran": True, "saw_begin": True}
    ] * 2  # 처리기는 begin 이 적은 state 를 보고, finish 는 둘이 적은 state 를 본다
    assert [f.handle for f in RECORDER.finished] == [
        {"n": 1, "tool": "write_ok"},
        {"n": 2, "tool": "write_ok"},
    ]
    assert (
        RECORDER.begun[0].request_path == ENTRY_PATH[mcp_entry]
    )  # context.request 로 앱이 요청을 읽는다
    assert _rows() == [] and second["result"]["isError"] is False


def test_begin_returning_none_still_gets_finish(mcp_entry: str) -> None:
    RECORDER.skip_reads = True
    with app_mcp(CALL_AUDIT=AUDITOR):
        _send(mcp_entry, _call("read_ok", {"title": "r"}))
        _send(mcp_entry, _call("write_ok", {"title": "w"}))
    assert [f.handle for f in RECORDER.finished] == [None, {"n": 2, "tool": "write_ok"}]
    assert _rows() == []  # 읽기 도구 기록 생략은 앱이 정한다 — 키트 행으로 되돌아가지 않는다


def test_audit_read_tools_setting_is_ignored_under_call_audit(mcp_entry: str) -> None:
    with app_mcp(CALL_AUDIT=AUDITOR, AUDIT_READ_TOOLS="off"):
        _send(mcp_entry, _call("read_ok"))
    assert [b.tool for b in RECORDER.begun] == ["read_ok"]  # 샘플링을 키트가 하지 않는다


# --- #127 에서 물려받는 규칙: 제한 밖 값 원문이 감사 쪽으로 가지 않는다 ---


def _everywhere(mcp_entry: str, secrets: tuple[str, ...], caplog: pytest.LogCaptureFixture) -> None:
    seen = json.dumps([vars(b) for b in RECORDER.begun], ensure_ascii=False, default=str)
    rows = json.dumps([r.meta for r in AuditEvent.objects.all()], ensure_ascii=False, default=str)
    for secret in secrets:
        assert secret not in seen, "begin 인자에 제한 밖 원문이 갔다"
        assert secret not in rows
        assert secret not in caplog.text


def test_begin_arguments_are_restricted_like_kit_audit(
    mcp_entry: str, caplog: pytest.LogCaptureFixture
) -> None:
    arguments = {"title": "공개-제목", "note": SECRET_BODY, "count": 3, "password": SECRET_PW}
    with app_mcp(CALL_AUDIT=AUDITOR, AUDIT_ARGS={"write_ok": ["title"], "*": []}):
        _send(mcp_entry, _call("write_ok", arguments))
        _send(mcp_entry, _call("write_forbidden", arguments))  # 스코프 거부 호출도 같은 제한
        _send(mcp_entry, _call("write_ok", {**arguments, "count": "x"}))  # 검사에 떨어짐
    ok, forbidden, invalid = (b.arguments for b in RECORDER.begun)
    assert ok == {
        "title": "공개-제목",
        "note": {"len": len(SECRET_BODY)},
        "count": {"len": 0},
        "password": "***",  # 이름이 secret 인 키는 모양과 무관하게 가린다(키트 감사 행과 같다)
    }
    assert forbidden["title"] == {"len": len("공개-제목")} and forbidden["note"] == {
        "len": len(SECRET_BODY)
    }  # `write_forbidden` 은 목록에 없어 `"*"` — 값은 모두 길이만
    assert set(invalid.values()) == {"***"}  # 검사 전 값은 목록에 있어도 남기지 않는다
    with caplog.at_level(logging.DEBUG):
        _everywhere(mcp_entry, (SECRET_BODY, SECRET_PW), caplog)


def test_unrestricted_tools_pass_values_but_still_mask_secrets(mcp_entry: str) -> None:
    """`AUDIT_ARGS` 가 없으면 지금처럼 전체 — 단 `secret` 은 가린다."""
    with app_mcp(CALL_AUDIT=AUDITOR):
        _send(mcp_entry, _call("write_ok", {"title": "t", "note": "b", "password": SECRET_PW}))
    arguments = RECORDER.begun[0].arguments
    assert arguments["title"] == "t" and arguments["note"] == "b"
    assert SECRET_PW not in json.dumps(arguments, ensure_ascii=False)


def test_bad_audit_args_close_to_lengths_only(mcp_entry: str) -> None:
    alerts: list[object] = []

    def listen(**kwargs: object) -> None:
        alerts.append(kwargs["boundary"])

    kit_ops_alert.connect(listen)
    try:
        with app_mcp(CALL_AUDIT=AUDITOR, AUDIT_ARGS={"write_ok": "title"}):  # 문자열 하나 — 틀린 값
            _send(mcp_entry, _call("write_ok", {"title": SECRET_BODY}))
    finally:
        kit_ops_alert.disconnect(listen)
    arguments = RECORDER.begun[0].arguments
    assert arguments["title"] == {"len": len(SECRET_BODY)}
    assert SECRET_BODY not in json.dumps(arguments, ensure_ascii=False)
    assert all(isinstance(v, dict) or v == "***" for v in arguments.values())  # 값 원문 없음
    assert "mcp-tool" in alerts


# --- 대체 자리가 실패할 때: 도구 결과·기본 감사가 빠지지 않는다 ---


def _watch_alerts() -> tuple[list[object], Callable[[], object]]:
    alerts: list[object] = []

    def listen(**kwargs: object) -> None:
        alerts.append(kwargs["boundary"])

    kit_ops_alert.connect(listen)
    return alerts, lambda: kit_ops_alert.disconnect(listen)


def test_begin_exception_blocks_the_tool_but_keeps_a_kit_row(
    mcp_entry: str, caplog: pytest.LogCaptureFixture
) -> None:
    RECORDER.begin_raises = True
    alerts, stop = _watch_alerts()
    arguments = {"title": "t", "note": SECRET_BODY}
    try:
        with (
            app_mcp(CALL_AUDIT=AUDITOR, AUDIT_ARGS={"*": ["title"]}),
            caplog.at_level(logging.DEBUG),
        ):
            single = _send(mcp_entry, _call("write_ok", arguments))
            batch = _send(
                mcp_entry,
                [_call("write_ok", arguments, 1), _call("read_ok", arguments, 2)],
                **BATCH,
            ).json()
    finally:
        stop()
    assert single.status_code == 200
    assert single.json()["error"]["code"] == -32603  # 도구 미실행·JSON-RPC 내부 오류
    assert [item["error"]["code"] for item in batch] == [-32603, -32603]
    assert EFFECTS == []  # 처리기는 돌지 않았다
    assert RECORDER.finished == []  # begin 이 실패한 호출은 finish 짝이 없다
    rows = _rows()
    assert [(r.meta["tool"], r.meta["outcome"], r.meta["error"]) for r in rows] == [
        ("write_ok", "audit_failed", "call_audit_failed"),
        ("write_ok", "audit_failed", "call_audit_failed"),
        ("read_ok", "audit_failed", "call_audit_failed"),
    ]
    assert rows[0].meta["call_audit"] == "begin_failed"
    args = rows[0].meta["args"]
    assert args["title"] == "t" and args["note"] == {"len": len(SECRET_BODY)}  # 제한 그대로
    assert SECRET_BODY not in json.dumps([r.meta for r in rows], ensure_ascii=False)
    assert alerts.count("mcp-call-audit") == 3
    assert CANARY not in single.content.decode()


def test_begin_exception_does_not_hide_scope_denial(mcp_entry: str) -> None:
    RECORDER.begin_raises = True
    with app_mcp(CALL_AUDIT=AUDITOR):
        response = _send(mcp_entry, _call("write_forbidden"))
    assert response.status_code == 403  # 스코프 판정은 훅에 기대지 않는다
    assert AuditEvent.objects.filter(kind="security", action="thing.admin").count() == 1
    assert _rows() == []


def test_finish_exception_keeps_response_and_adds_a_kit_row(
    mcp_entry: str, caplog: pytest.LogCaptureFixture
) -> None:
    RECORDER.finish_raises = True
    alerts, stop = _watch_alerts()
    try:
        with app_mcp():
            plain = _send(mcp_entry, _call("write_ok", {"title": "t"}))
        plain_rows = len(_rows())
        with app_mcp(CALL_AUDIT=AUDITOR), caplog.at_level(logging.DEBUG):
            hooked = _send(mcp_entry, _call("write_ok", {"title": "t"}))
            crashed = _send(mcp_entry, _call("write_crash"))
    finally:
        stop()
    assert hooked.json() == plain.json()  # 응답 불변
    assert crashed.json()["result"]["structuredContent"]["error"] == "internal_error"
    rows = _rows()[plain_rows:]
    assert [(r.meta["tool"], r.meta["outcome"]) for r in rows] == [
        ("write_ok", "ok"),
        ("write_crash", "tool_error"),
    ]  # 호출이 빠지지 않는다 — 키트 행이 대신 남는다
    assert {r.meta["call_audit"] for r in rows} == {"finish_failed"}
    assert alerts == ["mcp-call-audit"] * 2
    assert EFFECTS == ["t", "t"]


def test_scope_denial_comes_before_invalid_args_response(mcp_entry: str) -> None:
    """앱 인자 검증은 스코프 검사보다 먼저 돈다(begin 에 줄 인자 사본을 위해) — 그래도 응답은
    스코프 거부가 먼저다: 403 `insufficient_scope`, 보안 기록 하나, `finish` 는 denied 한 번."""
    with app_mcp(CALL_AUDIT=AUDITOR):
        response = _send(mcp_entry, _call("write_forbidden", {"count": "x"}))
    assert response.status_code == 403
    assert response.json()["error"]["data"]["error"] == "insufficient_scope"
    assert AuditEvent.objects.filter(kind="security", action="thing.admin").count() == 1
    assert [(f.outcome, f.code) for f in RECORDER.finished] == [("denied", "insufficient_scope")]
    assert set(RECORDER.begun[0].arguments.values()) == {"***"}  # 검사에 떨어진 값은 가려서
    assert _rows() == []


def test_finish_fallback_row_is_never_sampled_out(mcp_entry: str) -> None:
    """훅 실패로 남기는 키트 행은 `AUDIT_READ_TOOLS` 샘플링에서 빠지지 않는다 — 안 그러면 읽기
    도구 호출이 훅·키트 어느 쪽에도 남지 않는다."""
    RECORDER.finish_raises = True
    with app_mcp(CALL_AUDIT=AUDITOR, AUDIT_READ_TOOLS="off"):
        for _ in range(3):
            _send(mcp_entry, _call("read_ok"))
    rows = _rows()
    seen = [(r.meta["tool"], r.meta["call_audit"]) for r in rows]
    assert seen == [("read_ok", "finish_failed")] * 3


def test_finish_exception_on_scope_denial_changes_nothing_else(mcp_entry: str) -> None:
    RECORDER.finish_raises = True
    with app_mcp(CALL_AUDIT=AUDITOR):
        response = _send(mcp_entry, _call("write_forbidden"))
    assert response.status_code == 403
    assert AuditEvent.objects.filter(kind="security", action="thing.admin").count() == 1
    assert _rows() == []  # 스코프 거부는 보안 기록만 — 키트 감사 행을 만들지 않는다


def test_kit_row_fallback_carries_the_current_tenant(mcp_entry: str) -> None:
    RECORDER.finish_raises = True
    with app_mcp(CALL_AUDIT=AUDITOR):
        _send(mcp_entry, _call("write_ok", {"title": "t"}))
    other = Tenant.objects.create(slug="dasom", name="다솜")
    (row,) = _rows()
    assert row.tenant is not None and row.tenant.slug == "hanbit" and row.tenant != other


# --- 설정 ---


def test_bad_call_audit_setting_falls_back_to_kit_rows_with_alert(mcp_entry: str) -> None:
    alerts, stop = _watch_alerts()
    try:
        with app_mcp(CALL_AUDIT=BROKEN):
            response = _send(mcp_entry, _call("write_ok", {"title": "t"}))
            errors = [m.id for m in run_checks() if m.id == "kit_mcp.E005"]
    finally:
        stop()
    assert response.json()["result"]["isError"] is False
    assert [r.meta["outcome"] for r in _rows()] == [
        "ok"
    ]  # 키트 감사로 닫는다 — 감사는 빠지지 않는다
    assert alerts == ["mcp-call-audit"] and errors == ["kit_mcp.E005"]


def test_module_can_be_the_auditor(mcp_entry: str) -> None:
    mcp_call_audit_module.CALLS.clear()
    with app_mcp(CALL_AUDIT=MODULE_AUDITOR):
        _send(mcp_entry, _call("write_ok", {"title": "t"}))
    assert mcp_call_audit_module.CALLS == ["begin:write_ok:call", "finish:write_ok:ok"]


def test_system_check_values() -> None:
    def ids(**extra: object) -> list[str]:
        with app_mcp(**extra):
            return [m.id for m in run_checks() if m.id in {"kit_mcp.E005", "kit_mcp.W002"}]

    assert ids() == []
    assert ids(CALL_AUDIT=AUDITOR) == []
    assert ids(CALL_AUDIT="tests.mcp_call_audit.Recorder.reset") == [
        "kit_mcp.E005"
    ]  # begin·finish 없음
    assert ids(CALL_AUDIT=5) == ["kit_mcp.E005"]
    assert ids(CALL_AUDIT=AUDITOR, AUDIT_READ_TOOLS="off") == ["kit_mcp.W002"]  # 무시되는 설정
