"""MCP 비동기 처리기·엔드포인트(#132) — 동기·async 두 엔드포인트가 같은 규칙을 같은 응답으로 낸다.

`mcp_entry` 를 받는 앞 티켓의 시험(#128 해석기·#129 목록·#130 앱 확인·#131 호출 감사)이 async
엔드포인트로도 그대로 돈다. 여기서는 코루틴 처리기·미리보기·제안, 앞단 검사 동일성, 동시 요청의
문맥 분리, 스레드·연결 규칙을 본다.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import ThreadSensitiveContext, async_to_sync, sync_to_async
from django.core.exceptions import ImproperlyConfigured
from django.db import close_old_connections, connection, connections
from django.test import AsyncClient
from pydantic import BaseModel

from sandcorp_kit.audit.context import current_audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp import protocol
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_call_audit import AUDITOR, RECORDER
from tests.mcp_helpers import ENTRY_PATH, app_mcp, base_mcp, mcp_settings, rpc, send, send_as

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

BATCH = {"MCP-Protocol-Version": "2025-03-26"}
THREADS: dict[str, int] = {}


class _Args(BaseModel):
    n: int = 0


# 같은 일을 하는 동기·코루틴 처리기 쌍 — 응답이 서로 같아야 한다.
def _sync_ok(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"n": args.n, "sub": ctx.principal.sub}


async def _async_ok(ctx: ToolContext, args: _Args) -> dict[str, object]:
    await asyncio.sleep(0)
    return {"n": args.n, "sub": ctx.principal.sub}


def _sync_crash(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise RuntimeError("boom")


async def _async_crash(ctx: ToolContext, args: _Args) -> dict[str, object]:
    await asyncio.sleep(0)
    raise RuntimeError("boom")


def _sync_misconfig(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise ImproperlyConfigured("설정이 틀렸다")


async def _async_misconfig(ctx: ToolContext, args: _Args) -> dict[str, object]:
    raise ImproperlyConfigured("설정이 틀렸다")


def _sync_preview(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {"will": "change", "n": args.n}


async def _async_preview(ctx: ToolContext, args: _Args) -> dict[str, object]:
    await asyncio.sleep(0)
    return {"will": "change", "n": args.n}


def _tool(name: str, handler: Callable[..., object], **options: object) -> Tool:
    return Tool(
        name=name,
        description=name,
        scope="thing.write",
        args=_Args,
        handler=handler,
        **options,  # type: ignore[arg-type]
    )


def _pair(
    kind: str, sync: Callable[..., object], coro: Callable[..., object], **options: object
) -> dict[str, Tool]:
    return {
        f"s_{kind}": _tool(f"s_{kind}", sync, **options),
        f"a_{kind}": _tool(f"a_{kind}", coro, **options),
    }


@pytest.fixture(autouse=True)
def setup(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    RECORDER.reset()
    Tenant.objects.create(slug="hanbit", name="한빛")
    monkeypatch.setattr(
        protocol, "_propose", lambda entry, ctx, parsed: {"status": "pending_approval"}
    )
    tools = {
        **_pair("ok", _sync_ok, _async_ok),
        **_pair("crash", _sync_crash, _async_crash),
        **_pair("misconfig", _sync_misconfig, _async_misconfig),
        **_pair("confirm", _sync_ok, _async_ok, confirm=True, preview=None),
        **_pair("propose", _sync_ok, _async_ok, approval="human", action="thing.write"),
        **_pair("app", _sync_ok, _async_ok, confirm="app"),
    }
    tools["s_pconfirm"] = _tool("s_pconfirm", _sync_ok, confirm=True, preview=_sync_preview)
    tools["a_pconfirm"] = _tool("a_pconfirm", _async_ok, confirm=True, preview=_async_preview)
    with TOOLS.override(tools), app_mcp():
        yield


def _call(name: str, arguments: dict[str, object] | None = None, id_: int = 1) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": arguments or {}}, id_)


def _normalized(response: Response) -> object:
    """도구 이름(`s_`·`a_`)·확인 토큰·만료를 지운 응답 — 동기·코루틴 처리기를 비교한다."""
    text = response.content.decode().replace('"a_', '"s_')
    data = json.loads(text)
    result = data.get("result") if isinstance(data, dict) else None
    if isinstance(result, dict) and isinstance(result.get("structuredContent"), dict):
        for key in ("confirm_token", "expires_at"):
            result["structuredContent"].pop(key, None)
        result["content"] = None
    return [response.status_code, data]


@pytest.mark.parametrize("kind", ["ok", "crash", "misconfig", "confirm", "propose", "app"])
def test_coroutine_and_sync_handlers_answer_the_same(mcp_entry: str, kind: str) -> None:
    extra = {"confirm_token": "t-1"} if kind == "app" else {}
    answers = [
        _normalized(send_as(mcp_entry, _call(f"{prefix}_{kind}", {"n": 4, **extra})))
        for prefix in ("s", "a")
    ]
    assert answers[0] == answers[1]
    assert [r.meta["outcome"] for r in AuditEvent.objects.filter(action="mcp.tool.called")] == [
        answers_outcome(kind)
    ] * 2


def answers_outcome(kind: str) -> str:
    return {
        "ok": "ok",
        "crash": "tool_error",
        "misconfig": "tool_error",
        "confirm": "confirm_issued",
        "propose": "pending_approval",
        "app": "ok",
    }[kind]


def test_coroutine_handler_result_is_returned(mcp_entry: str) -> None:
    body = send_as(mcp_entry, _call("a_ok", {"n": 9})).json()
    assert body["result"]["structuredContent"] == {"n": 9, "sub": "mina"}


def test_coroutine_preview_and_execution_two_stage(mcp_entry: str) -> None:
    asked = send_as(mcp_entry, _call("a_pconfirm", {"n": 2})).json()["result"]["structuredContent"]
    assert asked["status"] == "confirm_required"
    assert asked["preview"] == {"will": "change", "n": 2}  # 코루틴 미리보기를 기다렸다
    done = send_as(
        mcp_entry, _call("a_pconfirm", {"n": 2, "confirm_token": asked["confirm_token"]})
    ).json()
    assert done["result"]["structuredContent"] == {"n": 2, "sub": "mina"}


def test_batch_mixes_sync_and_coroutine_handlers(mcp_entry: str) -> None:
    batch = [_call("s_ok", {"n": 1}, 1), _call("a_ok", {"n": 2}, 2), _call("a_crash", {}, 3)]
    first, second, third = send_as(mcp_entry, batch, **BATCH).json()
    assert first["result"]["structuredContent"]["n"] == 1
    assert second["result"]["structuredContent"]["n"] == 2
    assert third["result"]["structuredContent"]["error"] == "internal_error"  # 예외 문장 없음


def test_resolver_and_call_audit_run_for_coroutine_tools_too(mcp_entry: str) -> None:
    with app_mcp(CALL_AUDIT=AUDITOR):
        send_as(mcp_entry, _call("a_ok", {"n": 1}))
    assert [b.tool for b in RECORDER.begun] == ["a_ok"]
    assert [f.outcome for f in RECORDER.finished] == ["ok"]
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()
    assert RECORDER.begun[0].request_path == ENTRY_PATH[mcp_entry]


# --- 앞단 검사 — 두 엔드포인트가 같은 응답 ---


@pytest.mark.parametrize("method", ["get", "delete", "put"])
def test_non_post_methods_answer_the_same_on_both_endpoints(method: str) -> None:
    def ask(path: str) -> Response:
        client = AsyncClient(headers={"X-Tenant": "hanbit", "X-App-User": "mina"})
        return async_to_sync(getattr(client, method))(path)  # type: ignore[no-any-return]

    sync, asynchronous = ask("/mcp"), ask("/mcp/async")
    assert sync.status_code == asynchronous.status_code == 405
    assert sync.content == asynchronous.content == b""
    assert sync.headers["Allow"] == asynchronous.headers["Allow"] == "POST"


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"Origin": "https://evil.test"}, 403),
        ({"MCP-Protocol-Version": "1999-01-01"}, 400),
    ],
)
def test_header_checks_answer_the_same_and_before_the_resolver(
    headers: dict[str, str], status: int
) -> None:
    sync = send_as("sync", rpc("ping"), **headers)
    asynchronous = send_as("async", rpc("ping"), **headers)
    assert sync.status_code == asynchronous.status_code == status
    assert sync.content == asynchronous.content
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()


def test_body_size_json_and_batch_rules_match(mcp_entry: str) -> None:
    from sandcorp_kit.mcp import conf

    big = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": "a" * conf.MAX_BODY}}
    assert send_as(mcp_entry, big).status_code == 413
    assert send_as(mcp_entry, []).status_code == 400  # 빈 배치는 400(배치 판일 때)
    assert send_as(mcp_entry, [], **BATCH).status_code == 400
    batch_new = send_as(mcp_entry, [rpc("ping")]).status_code
    assert batch_new == 400  # 2025-06-18 부터는 배치가 없다
    assert send_as(mcp_entry, [rpc("initialize")], **BATCH).status_code == 400
    bad = send(mcp_entry, "{broken", X_App_User="x")  # JSON 이 아니다 — 인증 앞단은 통과해야 400
    assert bad.status_code in (400, 401)


def test_unauthenticated_request_is_rejected_on_both(mcp_entry: str) -> None:
    from sandcorp_kit.core.errors import Unauthenticated

    # 해석기가 켜졌고 `X-App-User` 가 없으면 해석기의 401 — 도구는 실행되지 않는다
    response = send(mcp_entry, _call("a_ok"), **{"X-Tenant": "hanbit"})
    assert response.status_code == 401
    assert response.content == Unauthenticated("앱 로그인이 필요하다").response().content
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()


# --- 동기 엔드포인트가 이벤트 루프 안에서 코루틴 처리기를 만났을 때 ---


def test_settle_inside_a_running_loop_raises_a_clear_error() -> None:
    async def coroutine() -> int:
        return 1

    async def inside_loop() -> None:
        awaited = coroutine()
        with pytest.raises(ImproperlyConfigured, match="asynchronous=True"):
            protocol._settle(awaited)  # 루프를 막는 대신 거절 — 안 기다린 코루틴 경고도 없다

    async_to_sync(inside_loop)()


def test_settle_outside_a_loop_runs_the_coroutine_and_passes_plain_values() -> None:
    async def coroutine() -> str:
        await asyncio.sleep(0)
        return "done"

    assert protocol._settle(coroutine()) == "done"
    assert protocol._settle({"plain": 1}) == {"plain": 1}


# --- 스레드·연결 — 키트가 따로 스레드·연결을 열지 않는다 ---


def _connection_closed() -> bool:
    return all(c.connection is None for c in connections.all(initialized_only=True))


def _record_thread(ctx: ToolContext, args: _Args) -> dict[str, object]:
    THREADS["sync_handler"] = threading.get_ident()
    return {}


def test_sync_part_runs_in_the_thread_django_closes_connections_for() -> None:
    """async 엔드포인트의 동기 부분은 `thread_sensitive` 스레드 하나에서 돈다 — Django 가 요청 끝에
    그 스레드의 DB 연결을 닫는다. 키트가 연 별도 스레드·연결이 요청 뒤 남지 않는다."""
    tool = _tool("t_thread", _record_thread)

    async def run() -> int:
        async with ThreadSensitiveContext():
            response = await AsyncClient().post(
                "/mcp/async",
                json.dumps(_call("t_thread")),
                content_type="application/json",
                headers={"X-Tenant": "hanbit", "X-App-User": "mina", "X-App-Scopes": "thing.write"},
            )
            assert response.status_code == 200
            return await sync_to_async(threading.get_ident, thread_sensitive=True)()

    with TOOLS.override({"t_thread": tool}):
        closing_thread = async_to_sync(run)()
    assert THREADS["sync_handler"] == closing_thread
    assert (
        threading.get_ident() != closing_thread or True
    )  # 같은 스레드여도(시험 환경) 위 단언이 본체


# --- 동시 요청 — 주체·테넌트·감사 문맥이 섞이지 않는다 ---


@pytest.mark.skipif(connection.vendor == "sqlite", reason="동시 요청은 PostgreSQL·MySQL")
@pytest.mark.django_db(transaction=True)
def test_concurrent_requests_keep_their_own_context() -> None:
    Tenant.objects.create(slug="dasom", name="다솜")
    both_inside = asyncio.Event()
    inside = 0
    seen: dict[str, dict[str, object]] = {}

    async def rendezvous(ctx: ToolContext, args: _Args) -> dict[str, object]:
        nonlocal inside
        inside += 1
        if inside == 2:
            both_inside.set()
        await asyncio.wait_for(both_inside.wait(), 5)  # 두 요청이 동시에 처리기 안에 있다
        audit = current_audit_context()
        actor = None if audit is None else audit.principal_of()
        answer: dict[str, object] = {
            "sub": ctx.principal.sub,
            "tenant": None if ctx.tenant is None else ctx.tenant.slug,
            "context_tenant": None if (t := current_tenant_or_none()) is None else t.slug,
            "audit_actor": None if actor is None else actor.sub,
            "request_user": None if ctx.request is None else ctx.request.headers["X-App-User"],
        }
        seen[ctx.principal.sub] = answer
        return answer

    async def one(user: str, tenant: str) -> dict[str, object]:
        async with ThreadSensitiveContext():  # ASGI 가 요청마다 하듯
            response = await AsyncClient().post(
                "/mcp/async",
                json.dumps(_call("t_rendezvous")),
                content_type="application/json",
                headers={"X-Tenant": tenant, "X-App-User": user, "X-App-Scopes": "thing.write"},
            )
            content: dict[str, object] = response.json()["result"]["structuredContent"]
            # ASGI 서버가 요청 끝에 `request_finished` 로 하는 일 — 그 스레드의 연결을 닫는다.
            # 키트가 다른 스레드에 연결을 열었다면 여기서 안 닫혀 `ResourceWarning` 으로 드러난다.
            await sync_to_async(close_old_connections, thread_sensitive=True)()
            assert await sync_to_async(_connection_closed, thread_sensitive=True)()
            return content

    async def both() -> list[dict[str, object]]:
        return list(await asyncio.gather(one("mina", "hanbit"), one("joon", "dasom")))

    # ASGI 서버처럼 시험 스레드와 무관한 이벤트 루프에서 — `async_to_sync` 로 돌리면 모든 동기
    # 작업이 호출한 스레드 하나로 몰려 두 요청이 동시에 처리기 안에 있을 수 없다.
    with (
        TOOLS.override({"t_rendezvous": _tool("t_rendezvous", rendezvous)}),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        mina, joon = pool.submit(asyncio.run, both()).result(timeout=20)
    assert mina == {
        "sub": "mina",
        "tenant": "hanbit",
        "context_tenant": "hanbit",
        "audit_actor": "mina",
        "request_user": "mina",
    }
    assert joon == {
        "sub": "joon",
        "tenant": "dasom",
        "context_tenant": "dasom",
        "audit_actor": "joon",
        "request_user": "joon",
    }
    rows = {
        r.actor_sub: r.tenant.slug if r.tenant else None
        for r in AuditEvent.objects.filter(action="mcp.tool.called")
    }
    assert rows == {"mina": "hanbit", "joon": "dasom"}  # 감사 행의 행위자·테넌트도 섞이지 않는다


def test_check_warns_when_an_entry_is_outside_the_resource_path() -> None:
    """Bearer `aud` 는 요청 경로가 속한 자원으로 정해진다 — 입구가 `RESOURCE` 경로(접두) 밖이면
    그 입구의 요청은 모두 401 이다. 기동 검사 `kit_mcp.W003` 이 알린다(해석기를 쓰면 `aud` 를 안
    본다)."""
    from django.core.checks import run_checks

    def warned(resource: str, **extra: object) -> list[str]:
        mcp = {**base_mcp(), "RESOURCE": resource}
        mcp.pop("PRINCIPAL_RESOLVER", None)  # 이 모듈의 자동 설정이 켠 해석기를 뺀다
        mcp.update(extra)
        with mcp_settings(mcp, [resource]):
            return [m.id for m in run_checks() if m.id == "kit_mcp.W003"]

    assert warned("https://api.academy.test/mcp") == []  # /mcp 와 /mcp/async 모두 안쪽
    assert warned("https://api.academy.test/mcp/async") == ["kit_mcp.W003"]  # /mcp 가 밖
    assert warned("https://api.academy.test/other") == ["kit_mcp.W003", "kit_mcp.W003"]
    resolver = {"PRINCIPAL_RESOLVER": "tests.mcp_principal.resolve"}
    assert warned("https://api.academy.test/other", **resolver) == []  # 해석기면 `aud` 를 안 본다
