"""`ATOMIC_REQUESTS=True` 앱 아래의 MCP 입구 — 동기·비동기 둘 다 200.

Django 는 async 뷰를 `ATOMIC_REQUESTS` 로 감쌀 수 없어 `RuntimeError` 를 낸다. 키트는 도구를
트랜잭션으로 감싸지 않으므로 async 입구는 `non_atomic_requests` 로 빠진다(spec `mcp.md` 「전송」).
동기 입구는 그대로 요청 전체가 한 트랜잭션이다(앱이 바란 것).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from django.db import connection
from pydantic import BaseModel

from sandcorp_kit.core.models import Tenant
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_helpers import app_mcp, rpc, send_as

pytestmark = pytest.mark.django_db

DEPTH: list[int] = []


class _Args(BaseModel):
    n: int = 0


def _probe(ctx: ToolContext, args: _Args) -> dict[str, object]:
    DEPTH.append(len(connection.savepoint_ids))
    return {"ok": True}


PROBE = Tool(
    name="t_probe", description="p", scope="thing.read", args=_Args, handler=_probe, read_only=True
)


@pytest.fixture(autouse=True)
def app() -> Iterator[None]:
    Tenant.objects.create(slug="hanbit", name="한빛")
    DEPTH.clear()
    with TOOLS.override({PROBE.name: PROBE}), app_mcp():
        yield


@pytest.fixture
def atomic_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", True)


@pytest.mark.usefixtures("atomic_requests")
def test_every_entry_answers_under_atomic_requests(mcp_entry: str) -> None:
    assert send_as(mcp_entry, rpc("initialize")).status_code == 200
    assert send_as(mcp_entry, rpc("tools/list")).status_code == 200
    call = rpc("tools/call", {"name": "t_probe", "arguments": {}})
    response = send_as(mcp_entry, call)
    assert response.status_code == 200
    assert response.json()["result"]["structuredContent"] == {"ok": True}
    batch = send_as(mcp_entry, [call, rpc("ping", id_=2)], **{"MCP-Protocol-Version": "2025-03-26"})
    assert batch.status_code == 200


@pytest.mark.usefixtures("atomic_requests")
def test_only_the_sync_entry_runs_inside_the_request_transaction(mcp_entry: str) -> None:
    """동기 입구는 Django 가 요청 전체를 `atomic` 으로 감싼다(도구도 그 안 — 앱이 바란 것).
    async 입구는 감싸지 않는다 — 키트가 도구를 트랜잭션으로 감싸지 않으니 같은 규칙이다."""
    baseline = len(connection.savepoint_ids)  # django_db 시험 트랜잭션 안의 깊이
    send_as(mcp_entry, rpc("tools/call", {"name": "t_probe", "arguments": {}}))
    expected = baseline + (1 if mcp_entry == "sync" else 0)
    assert [expected] == DEPTH
