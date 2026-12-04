"""감사·보안 기록의 문자열에 든 NUL(`\\x00`) — PostgreSQL 의 `text`·`jsonb` 는 못 저장한다(#141).

규칙 한 곳: `audit.record.save` 가 쓰기 직전에 모든 문자열(키·값, 중첩 포함)의 NUL 을 눈에 보이는
표지 `\\u0000`(역슬래시 `u0000` 6글자)로 바꾼다. 감사는 빠지지 않고 응답은 NUL 없는 요청과 같은
모양이다. 도구 인자 자체는 거부하지 않는다(앱 도구가 받을지 정한다).

입구마다: MCP 키트 감사(성공·인자 거부 둘)·`CALL_AUDIT` begin 실패·finish 실패 대체 행·스코프 거부
보안 기록을 단일·배치·동기·비동기로, 그리고 `record_change`·`record_security`(MCP 밖의 모든 호출은
이 둘을 지난다).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest
from django.core.management import call_command
from pydantic import BaseModel

from sandcorp_kit.ai import actions
from sandcorp_kit.ai.models import Proposal
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import NUL_MARK, record_change
from sandcorp_kit.audit.security import on_worker_denied, record_security
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_call_audit import AUDITOR, RECORDER
from tests.mcp_helpers import app_mcp, rpc, send_as

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BATCH = {"MCP-Protocol-Version": "2025-03-26"}
NUL = "\x00"


class _Args(BaseModel):
    title: str = ""
    count: int = 0


def _ok(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"ok": True}


def _tool(name: str, scope: str = "thing.write") -> Tool:
    return Tool(name=name, description=name, scope=scope, args=_Args, handler=_ok, read_only=False)


@pytest.fixture(autouse=True)
def setup() -> Iterator[None]:
    RECORDER.reset()
    Tenant.objects.create(slug="hanbit", name="한빛")
    propose = Tool(
        "t_human",
        "t_human",
        "thing.write",
        _Args,
        _ok,
        read_only=False,
        approval="human",
        action="test.nul",
    )
    tools = {t.name: t for t in (_tool("t_ok"), _tool("t_forbidden", "thing.admin"), propose)}
    with TOOLS.override(tools), actions.ACTIONS.override({}):
        actions.register(actions.Action("test.nul", "thing.write", lambda ctx, payload: {}))
        yield


def _call(name: str, arguments: dict[str, object], id_: int = 1) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": arguments}, id_)


def _send(entry: str, body: object, **headers: str) -> Response:
    return send_as(entry, body, "thing.read thing.write", **headers)


def _proposals() -> int:
    with with_tenant(Tenant.objects.get(slug="hanbit")):
        return Proposal.objects.count()


def _kit_rows() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action="mcp.tool.called").order_by("id"))


def _everything() -> str:
    """감사 표 전체를 글로 — NUL 이 어디에도 남지 않았는지 본다."""
    rows = AuditEvent.objects.all()
    return json.dumps(
        [[r.action, r.target_id, r.meta, r.changes, r.actor_display] for r in rows],
        ensure_ascii=False,
    )


def _shape(response: Response) -> tuple[int, object, object]:
    """응답 계약 — 상태 코드, JSON-RPC 오류 코드, 도구 결과의 `isError`."""
    data = json.loads(response.content)
    result = data.get("result")
    return (
        response.status_code,
        (data.get("error") or {}).get("code"),
        None if result is None else result.get("isError"),
    )


def _twin(arguments: dict[str, object]) -> dict[str, object]:
    """NUL 을 보통 글자로 바꾼 같은 인자 — 응답 모양을 견주는 대조군."""
    twin: dict[str, object] = json.loads(json.dumps(arguments).replace("\\u0000", "X"))
    return twin


# (a) 기본 키트 감사 — 값 / (e) 인자 검증 실패 — 허용 목록 밖 키·잘못된 타입의 값
ARGUMENTS = [
    ({"title": f"a{NUL}b"}, "ok"),
    ({"title": "a", f"ex{NUL}tra": 1}, "invalid_args"),  # 키에 NUL — 마스크된 값에도 키는 남는다
    ({"count": f"x{NUL}"}, "invalid_args"),  # 타입이 틀린 값 — 값은 `***`
]


@pytest.mark.parametrize(("arguments", "outcome"), ARGUMENTS)
def test_kit_audit_row_survives_nul_arguments(
    mcp_entry: str, arguments: dict[str, object], outcome: str
) -> None:
    with app_mcp():
        response = _send(mcp_entry, _call("t_ok", arguments))
        control = _send(mcp_entry, _call("t_ok", _twin(arguments)))
    assert _shape(response) == _shape(control)
    rows = _kit_rows()
    assert [r.meta["outcome"] for r in rows] == [outcome, outcome]  # 감사 행 1개씩
    assert NUL not in _everything()


def test_nul_in_value_is_replaced_by_the_visible_mark(mcp_entry: str) -> None:
    with app_mcp():
        _send(mcp_entry, _call("t_ok", {"title": f"a{NUL}b"}))
    (row,) = _kit_rows()
    assert row.meta["args"] == {"title": f"a{NUL_MARK}b", "count": 0}
    assert NUL_MARK == "\\u0000" and len(NUL_MARK) == 6


def test_nul_in_key_is_replaced(mcp_entry: str) -> None:
    with app_mcp():
        _send(mcp_entry, _call("t_ok", {f"ex{NUL}tra": 1}))
    (row,) = _kit_rows()
    assert list(row.meta["args"]) == [f"ex{NUL_MARK}tra"]


def test_batch_with_nul_keeps_every_row(mcp_entry: str) -> None:
    batch = [
        _call("t_ok", {"title": f"1{NUL}"}, 1),
        _call("t_ok", {f"k{NUL}": 1}, 2),
        _call("t_ok", {"title": "3"}, 3),
    ]
    with app_mcp():
        response = _send(mcp_entry, batch, **BATCH)
    assert response.status_code == 200 and len(response.json()) == 3
    # 행 id 는 ULID 라 같은 ms 안에서는 순서가 무작위다 — 호출 순서가 아니라 행마다의 결과를 센다.
    assert sorted(r.meta["outcome"] for r in _kit_rows()) == ["invalid_args", "ok", "ok"]
    assert NUL not in _everything()


# (b) `CALL_AUDIT.begin` 이 실패해 키트가 대신 남기는 행 / (c) finish 실패 대체 행
@pytest.mark.parametrize("failing", ["begin", "finish"])
def test_call_audit_fallback_row_survives_nul(mcp_entry: str, failing: str) -> None:
    arguments: dict[str, object] = {"title": f"a{NUL}b"}
    with app_mcp(CALL_AUDIT=AUDITOR):
        setattr(RECORDER, f"{failing}_raises", True)
        response = _send(mcp_entry, _call("t_ok", arguments))
        control = _send(mcp_entry, _call("t_ok", _twin(arguments)))
    assert _shape(response) == _shape(control)
    assert _shape(response) == ((200, -32603, None) if failing == "begin" else (200, None, False))
    rows = _kit_rows()
    assert len(rows) == 2 and NUL not in _everything()
    assert rows[0].meta["call_audit"] == f"{failing}_failed"
    assert rows[0].meta["args"] == {"title": f"a{NUL_MARK}b", "count": 0}


# (d) 스코프 거부 — 보안 기록만(키트 행 없음), 응답 403
def test_scope_denial_with_nul_arguments(mcp_entry: str) -> None:
    arguments: dict[str, object] = {"title": f"a{NUL}", f"k{NUL}": 1}
    with app_mcp():
        response = _send(mcp_entry, _call("t_forbidden", arguments))
    assert response.status_code == 403
    assert _kit_rows() == []
    (row,) = AuditEvent.objects.filter(kind="security", action="thing.admin")
    assert row.meta["reason"] == "scope" and NUL not in _everything()


def test_scope_denial_hook_gets_the_copy_and_no_kit_row(mcp_entry: str) -> None:
    """대체 훅이 켜지면 인자 사본은 훅으로만 간다 — NUL 을 어떻게 쓸지는 앱 몫."""
    with app_mcp(CALL_AUDIT=AUDITOR):
        response = _send(mcp_entry, _call("t_forbidden", {"title": f"a{NUL}"}))
    assert response.status_code == 403
    assert RECORDER.begun[0].arguments == {"title": f"a{NUL}", "count": 0}
    assert _kit_rows() == []


# 승인 큐 제안은 인자 원문을 `Proposal.payload` 에 저장한다 — 승인 뒤 그대로 실행되는 값이라
# 바꿔 두지 않고 거부한다(`isError` 결과 `invalid_args`, 감사 행 1개, 제안 행 없음).
def test_human_approval_tool_refuses_nul_payload(mcp_entry: str) -> None:
    with app_mcp():
        response = _send(mcp_entry, _call("t_human", {"title": f"a{NUL}"}))
    result = json.loads(response.content)["result"]
    assert response.status_code == 200 and result["isError"] is True
    assert result["structuredContent"]["error"] == "invalid_args"
    assert _proposals() == 0
    (row,) = _kit_rows()
    assert row.meta["error"] == "invalid_args" and NUL not in _everything()


def test_human_approval_tool_still_proposes_without_nul(mcp_entry: str) -> None:
    with app_mcp():
        response = _send(mcp_entry, _call("t_human", {"title": "a"}))
    assert json.loads(response.content)["result"]["isError"] is False
    assert _proposals() == 1


# --- MCP 밖의 입구: `record_change`·`record_security`(HTTP·관리 명령·워커·notify·perm) ---


def test_record_change_replaces_nul_in_every_string() -> None:
    principal = Principal(iss="kit:session", sub="7", kind="user", via="api", display=f"d{NUL}")
    with audit_context(principal, request_id=f"r{NUL}", meta={f"c{NUL}": f"v{NUL}"}):
        event = record_change(
            f"act{NUL}",
            target_type=f"tt{NUL}",
            target_id=f"id{NUL}",
            changes={f"f{NUL}": (f"a{NUL}", [f"b{NUL}", {f"k{NUL}": f"v{NUL}"}])},
            meta={"deep": {"list": [f"x{NUL}", {f"y{NUL}": 1}]}},
        )
    stored = AuditEvent.objects.get(pk=event.pk)
    assert NUL not in _everything()
    assert stored.action == f"act{NUL_MARK}" and stored.target_id == f"id{NUL_MARK}"
    assert (stored.target_type, stored.actor_display) == (f"tt{NUL_MARK}", f"d{NUL_MARK}")
    assert stored.request_id.endswith(NUL_MARK)
    assert stored.changes == {
        f"f{NUL_MARK}": [f"a{NUL_MARK}", [f"b{NUL_MARK}", {f"k{NUL_MARK}": f"v{NUL_MARK}"}]]
    }
    assert stored.meta["deep"] == {"list": [f"x{NUL_MARK}", {f"y{NUL_MARK}": 1}]}
    assert stored.meta[f"c{NUL_MARK}"] == f"v{NUL_MARK}"


def test_record_security_replaces_nul_in_meta() -> None:
    event = record_security(f"mcp.origin{NUL}", "origin", meta={"origin": f"https://x{NUL}"})
    assert event is not None
    stored = AuditEvent.objects.get(pk=event.pk)
    assert stored.action == f"mcp.origin{NUL_MARK}"
    assert stored.meta == {"origin": f"https://x{NUL_MARK}", "reason": "origin"}


def test_keys_that_collide_after_replacement_are_both_kept() -> None:
    """NUL 이 든 키와 글자 그대로 `\\u0000` 인 키가 같아져도 하나가 말없이 빠지지 않는다."""
    event = record_change(
        "a", target_type="t", target_id="1", changes={}, meta={f"x{NUL}": 1, "x\\u0000": 2}
    )
    assert AuditEvent.objects.get(pk=event.pk).meta == {"x\\u0000": 1, "x\\u0000#2": 2}


def test_text_without_nul_is_stored_as_is() -> None:
    event = record_change("a", target_type="t", target_id="1", changes={"f": ("가", None)})
    assert AuditEvent.objects.get(pk=event.pk).changes == {"f": ["가", None]}


def test_hash_chain_rows_with_nul_verify() -> None:
    """해시는 저장되는 값(표지로 바꾼 뒤)으로 낸다 — 검사 명령이 끊김으로 보지 않는다."""
    record_change("a", target_type="t", target_id="1", changes={"f": (f"x{NUL}", "y")})
    record_security("s", "r", meta={"k": f"v{NUL}"})
    call_command("kit_audit_verify")


def test_origin_header_with_nul_still_answers_403_and_records(mcp_entry: str) -> None:
    """HTTP 입구(`mcp.origin`) — 보안 기록의 `origin` 값."""
    with app_mcp():
        response = _send(mcp_entry, rpc("ping"), Origin=f"https://evil{NUL}.example")
    assert response.status_code == 403
    (row,) = AuditEvent.objects.filter(action="mcp.origin")
    assert row.meta["origin"] == f"https://evil{NUL_MARK}.example" and NUL not in _everything()


def test_worker_denied_with_nul_source_is_recorded() -> None:
    """워커 입구(`kit_worker_denied` → `worker.denied`) — 일거리 이름이 `source`."""
    on_worker_denied(NotPermitted, NotPermitted("x"), source=f"job{NUL}")
    (row,) = AuditEvent.objects.filter(action="worker.denied")
    assert row.meta["source"] == f"job{NUL_MARK}" and NUL not in _everything()
