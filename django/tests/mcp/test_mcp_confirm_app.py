"""앱 소유 2단계 확인 `Tool.confirm="app"`(#130) — 키트는 `confirm_token` 을 꺼내 `ToolContext`
로 넘기고 처리기를 한 번만 부른다(발급·소비·미리보기 없음). 입구마다 같은 표."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping

import pytest
from django.core.exceptions import ImproperlyConfigured
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.models import UsedConfirmToken
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_helpers import app_mcp, rpc, send_as

pytestmark = pytest.mark.django_db

BATCH = {"MCP-Protocol-Version": "2025-03-26"}
TOKEN = "앱-확인-토큰-원문-77c1"
SEEN: list[str | None] = []


class _Args(BaseModel):
    n: int = 0


def _handler(ctx: ToolContext, args: _Args) -> dict[str, object]:
    SEEN.append(ctx.confirm_token)
    return {"token": ctx.confirm_token, "n": args.n, "repr_has_token": TOKEN in repr(ctx)}


def _tool(name: str, **options: object) -> Tool:
    return Tool(
        name=name,
        description=name,
        scope="thing.write",
        args=_Args,
        handler=_handler,
        **options,  # type: ignore[arg-type]
    )


APP = _tool("t_app", confirm="app", confirm_description="앱 발급 확인 번호")
APP_DEFAULT = _tool("t_app_default", confirm="app")
KIT = _tool("t_kit", confirm=True)
PLAIN = _tool("t_plain")


@pytest.fixture(autouse=True)
def tools() -> Iterator[None]:
    SEEN.clear()
    Tenant.objects.create(slug="hanbit", name="한빛")
    with TOOLS.override({t.name: t for t in (APP, APP_DEFAULT, KIT, PLAIN)}), app_mcp():
        yield


def _call(
    name: str, arguments: Mapping[str, object] | None = None, id_: int = 1
) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": dict(arguments or {})}, id_)


def _result(entry: str, name: str, **arguments: object) -> dict[str, object]:
    body = send_as(entry, _call(name, arguments)).json()
    return body["result"]  # type: ignore[no-any-return]


def test_handler_gets_the_token_once_and_nothing_is_issued(mcp_entry: str) -> None:
    result = _result(mcp_entry, "t_app", n=3, confirm_token=TOKEN)
    assert result["isError"] is False
    assert result["structuredContent"] == {"token": TOKEN, "n": 3, "repr_has_token": False}
    assert SEEN == [TOKEN]  # 처리기는 한 번 — 미리보기·발급 분기 없음
    assert not UsedConfirmToken.objects.exists()
    outcomes = list(
        AuditEvent.objects.filter(action="mcp.tool.called").values_list("meta", flat=True)
    )
    assert [m["outcome"] for m in outcomes] == ["ok"]  # `confirm_issued` 행이 없다


def test_without_token_the_handler_runs_with_none(mcp_entry: str) -> None:
    """토큰이 없어도 키트는 미리보기를 만들지 않는다 — 앱 처리기가 정한다."""
    result = _result(mcp_entry, "t_app", n=1)
    assert result["structuredContent"]["token"] is None  # type: ignore[index]
    assert SEEN == [None]


@pytest.mark.parametrize("bad", [5, ["x"], {"a": 1}, True, 1.5])
def test_non_string_token_is_invalid_args(mcp_entry: str, bad: object) -> None:
    body = send_as(mcp_entry, _call("t_app", dict(confirm_token=bad))).json()
    assert body["error"]["data"] == {
        "error": "invalid_args",
        "fields": {"confirm_token": ["invalid_args"]},
    }
    assert SEEN == []  # 처리기는 돌지 않는다
    batch = send_as(
        mcp_entry, [_call("t_app", dict(confirm_token=bad), 1), _call("t_app", id_=2)], **BATCH
    ).json()
    assert batch[0]["error"]["code"] == -32602 and batch[1]["result"]["isError"] is False


def test_batch_calls_get_their_own_tokens(mcp_entry: str) -> None:
    batch = [
        _call("t_app", dict(confirm_token="a-1"), 1),
        _call("t_app", dict(confirm_token="b-2"), 2),
    ]
    first, second = send_as(mcp_entry, batch, **BATCH).json()
    assert first["result"]["structuredContent"]["token"] == "a-1"
    assert second["result"]["structuredContent"]["token"] == "b-2"


def test_token_value_is_nowhere_in_audit(mcp_entry: str) -> None:
    _result(mcp_entry, "t_app", confirm_token=TOKEN)  # 성공
    send_as(mcp_entry, _call("t_app", dict(confirm_token=TOKEN, stray=1)))  # 인자 거부
    rows = AuditEvent.objects.all()
    assert rows.exists()
    for row in rows:
        assert TOKEN not in json.dumps(row.meta, ensure_ascii=False)
        assert TOKEN not in json.dumps(row.changes if hasattr(row, "changes") else {}, default=str)


def test_input_schema_has_the_token_property(mcp_entry: str) -> None:
    listed = send_as(mcp_entry, rpc("tools/list")).json()["result"]["tools"]
    by_name = {t["name"]: t["inputSchema"]["properties"] for t in listed}
    assert by_name["t_app"]["confirm_token"] == {
        "type": "string",
        "description": "앱 발급 확인 번호",
    }
    assert by_name["t_app_default"]["confirm_token"]["description"] == "앱이 정한 확인 토큰"
    assert by_name["t_kit"]["confirm_token"]["description"].startswith(
        "첫 호출이 돌려준"
    )  # 지금 그대로
    assert "confirm_token" not in by_name["t_plain"]


def test_existing_confirm_modes_are_unchanged(mcp_entry: str) -> None:
    asked = _result(mcp_entry, "t_kit", n=2)["structuredContent"]
    assert asked["status"] == "confirm_required"  # type: ignore[index]
    assert SEEN == []
    done = _result(mcp_entry, "t_kit", n=2, confirm_token=asked["confirm_token"])  # type: ignore[index]
    assert done["isError"] is False
    assert SEEN == [None]  # 키트 확인 도구의 `ctx.confirm_token` 은 늘 None — 키트가 이미 썼다
    assert UsedConfirmToken.objects.count() == 1


def test_plain_tool_still_rejects_the_confirm_argument(mcp_entry: str) -> None:
    body = send_as(mcp_entry, _call("t_plain", {"confirm_token": "x"})).json()
    assert body["error"]["data"]["fields"] == {"confirm_token": ["invalid_args"]}


def test_registration_rules() -> None:
    class Reserved(BaseModel):
        confirm_token: str = ""

    def build(**options: object) -> Tool:
        return _tool("t_bad", **options)

    with TOOLS.override({}):
        with pytest.raises(ImproperlyConfigured, match="approval"):
            TOOLS.register("t_bad", build(confirm="app", approval="human", action="thing.write"))
        with pytest.raises(ImproperlyConfigured, match="예약어"):
            TOOLS.register(
                "t_bad",
                Tool(
                    name="t_bad",
                    description="x",
                    scope="thing.write",
                    args=Reserved,
                    handler=_handler,
                    confirm="app",
                ),
            )
        with pytest.raises(ImproperlyConfigured, match="confirm 은"):
            TOOLS.register("t_bad", build(confirm="yes"))
        with pytest.raises(ImproperlyConfigured, match="preview"):
            TOOLS.register("t_bad", build(confirm="app", preview=_handler))
        TOOLS.register("t_ok", _tool("t_ok", confirm="app"))
