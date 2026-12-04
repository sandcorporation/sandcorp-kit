"""오류 호환 벡터(`spec/vectors/core/compat/errors/`) — 옮기기 전 동작을 고정한다(M0.2 ①).

Y01 이 지금 코드에서 찍었고, Y02–Y04 가 오류를 갈래로 옮긴 뒤에도 같은 벡터가 통과해야 한다.
의도한 변경(C1–C4·C9)은 그 티켓이 벡터 값을 고치고 PR 에 적는다.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import Client, RequestFactory, override_settings
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core import outbox, worker
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.clock import clock as current_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import KitError
from sandcorp_kit.core.ext.testing import for_this_test
from sandcorp_kit.core.middleware import TenantMiddleware, answer
from sandcorp_kit.core.models import Outbox, Tenant
from sandcorp_kit.core.signals import kit_error_answered
from sandcorp_kit.jobs import registry, runner
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.jobs.registry import JobContext
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from sandcorp_kit.notify.solapi import webhook_signature
from sandcorp_kit.notify.webhooks import register_endpoint
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.sheets.reader import row_error
from sandcorp_kit.sheets.spec import CellError, Column
from tests.mcp_helpers import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member
from tests.vectors import Case, cases, load

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

HTTP = load("core/compat/errors/http.json")
MCP_TOOL = load("core/compat/errors/mcp-tool.json")
WORKER = load("core/compat/errors/worker.json")
START = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TOPIC = "test.compat"
MCP_RESOURCE = "https://api.academy.test/mcp"


def _symbol(path: str) -> type[BaseException]:
    module, _, name = path.rpartition(".")
    found = getattr(importlib.import_module(module), name)
    assert isinstance(found, type) and issubclass(found, BaseException), path
    return found


def build(spec: Case) -> BaseException:
    """벡터의 `{"class", "args", "kwargs"}` 로 예외를 만든다."""
    return _symbol(spec["class"])(*spec["args"], **spec.get("kwargs", {}))


# --- http ---


def observe_http(case: Case) -> dict[str, object]:
    error = build(case)
    assert isinstance(error, KitError)
    sent: list[object] = []

    def receiver(sender: object, **kwargs: object) -> None:
        sent.append(kwargs["error"])

    kit_error_answered.connect(receiver, weak=False)
    try:
        response = answer(RequestFactory().get("/x"), error)
    finally:
        kit_error_answered.disconnect(receiver)
    return {
        "status": response.status_code,
        "body": json.loads(response.content),
        "headers": {
            k: v for k, v in response.items() if k.lower() in ("www-authenticate", "retry-after")
        },
        "security": bool(error.security),
        "signal": len(sent),
    }


BRANCHES = load("core/errors.json")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    cases(HTTP, {"class", "args", "kwargs"}) + cases(BRANCHES, {"class", "args", "kwargs"}),
)
def test_http(case: Case) -> None:
    assert observe_http(case) == case["expect"]


# --- mcp-tool ---


class _NoArgs(BaseModel):
    pass


@pytest.fixture
def mcp_token(db: None) -> str:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    role = Role.objects.create(tenant=hanbit, key="all", name="all", scopes=["thing.read"])
    agent = member(hanbit, "agent")
    RoleAssignment.objects.create(membership=agent, role=role)
    app = oauth_client("claude", scopes=("thing.read",))
    return kit_token(agent.user, app, hanbit, scope="thing.read", resource=MCP_RESOURCE)


def observe_mcp_tool(case: Case, token: str) -> dict[str, object]:
    def handler(ctx: ToolContext, args: _NoArgs) -> object:
        raise build(case["raise"])

    tool = Tool(name="t_compat", description="c", scope="thing.read", args=_NoArgs, handler=handler)
    before = set(AuditEvent.objects.values_list("pk", flat=True))
    with TOOLS.override({tool.name: tool}):
        body = post(
            Client(),
            rpc("tools/call", {"name": "t_compat", "arguments": {}}),
            token=token,
            **{"X-Tenant": "hanbit"},
        ).json()
    new = AuditEvent.objects.exclude(pk__in=before).order_by("action")
    call = new.get(action="mcp.tool.called")
    return {
        "result": body["result"],
        "audit": {"outcome": call.meta["outcome"], "error": call.meta["error"]},
        "audit_actions": [event.action for event in new],
    }


@pytest.mark.parametrize("case", cases(MCP_TOOL, {"raise"}))
def test_mcp_tool(case: Case, mcp_token: str) -> None:
    assert observe_mcp_tool(case, mcp_token) == case["expect"]


# --- worker ---


@dataclass
class _Handler:
    send_raises: BaseException | None = None
    lookup: Case | str | None = None
    lookup_after: str | None = None  # 첫 조회 뒤의 결과(E1 — 일시 실패 뒤 다시 조회)
    sends: int = 0
    lookups: int = 0
    failed_calls: list[str] = field(default_factory=list)

    def send(self, row: Outbox) -> None:
        self.sends += 1
        if self.send_raises is not None:
            raise self.send_raises

    def lookup_(self, row: Outbox) -> outbox.Seen:
        self.lookups += 1
        if self.lookups > 1 and self.lookup_after is not None:
            return outbox.Seen(self.lookup_after)
        if isinstance(self.lookup, dict):
            raise build(self.lookup)
        return outbox.Seen(self.lookup)

    def failed(self, row: Outbox, error: str) -> None:
        self.failed_calls.append(f"{row.status}:{error}")


class _Adapter:
    def __init__(self, handler: _Handler) -> None:
        self.handler = handler

    def send(self, row: Outbox) -> None:
        self.handler.send(row)

    def lookup(self, row: Outbox) -> outbox.Seen:
        return self.handler.lookup_(row)

    def failed(self, row: Outbox, error: str) -> None:
        self.handler.failed(row, error)


@pytest.fixture
def clock() -> Iterator[FixedClock]:
    with use_clock(FixedClock(START)) as value:
        assert isinstance(value, FixedClock)
        yield value


def _outbox(case: Case) -> dict[str, object]:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    handler = _Handler(
        send_raises=build(case["send_raises"]) if "send_raises" in case else None,
        lookup=case.get("lookup"),
        lookup_after=case.get("lookup_after"),
    )
    for_this_test(outbox.HANDLERS.override({TOPIC: _Adapter(handler)}))
    with with_tenant(tenant):
        row = outbox.enqueue(TOPIC, {"n": 1}, idempotency_key="k1")
    start = case["start"]
    rows = Outbox.objects.filter(pk=row.pk)
    if start == "last_attempt":
        rows.update(attempts=row.max_attempts - 1)
    elif start == "reclaimed":
        rows.update(
            status=Outbox.Status.SENDING, attempts=1, locked_until=START - timedelta(seconds=1)
        )
    elif start == "retry_wait":
        rows.update(status=Outbox.Status.PENDING, attempts=1, last_error="일시")
    else:
        assert start == "new", start
    worker.run_once("w1")
    if "rerun_after_minutes" in case:  # 다음 집기(E1 #80 — 재조회가 실패한 행은 다시 lookup 부터)
        current = current_clock()
        assert isinstance(current, FixedClock)
        current.advance(case["rerun_after_minutes"] * 60)
        worker.run_once("w1")
    row.refresh_from_db()
    return {
        "status": row.status,
        "attempts": row.attempts,
        "last_error": row.last_error,
        "due_in_minutes": round((row.due_at - START).total_seconds() / 60),
        "failed": handler.failed_calls,
        "send_calls": handler.sends,
        "lookup_calls": handler.lookups,
    }


def _jobrun(case: Case) -> dict[str, object]:
    calls: list[str] = []

    def body(run: JobContext) -> str:
        calls.append(run.key)
        if "body_raises" in case:
            raise build(case["body_raises"])
        return "ok"

    registry.periodic(
        "t.compat", cron="0 * * * *", tz="UTC", scope="global", retries=case["retries"]
    )(body)
    run = runner.run_now("t.compat", "w1")
    row = JobRun.objects.get(pk=run.pk)
    return {"status": row.status, "attempts": row.attempts, "error": row.error, "calls": len(calls)}


def observe_worker(case: Case) -> dict[str, object]:
    return _outbox(case) if case["target"] == "outbox" else _jobrun(case)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    cases(
        WORKER,
        {
            "target",
            "start",
            "send_raises",
            "lookup",
            "retries",
            "body_raises",
            "rerun_after_minutes",
            "lookup_after",
        },
    ),
)
def test_worker(case: Case, clock: FixedClock, monkeypatch: pytest.MonkeyPatch) -> None:
    for_this_test(registry.JOBS.override({}, clear=True))
    assert observe_worker(case) == case["expect"]


# --- direct(웹훅·readyz) ---

DIRECT = load("core/compat/errors/direct.json")
CORE_READY_CHECKS = frozenset({"db", "outbox", "worker", "ops"})


def _webhook(op: str) -> Response:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant):
        endpoint = register_endpoint()
    url = f"/kit/notify/webhooks/solapi/{endpoint.pk}/"
    body = b'{"not": "a list"}'
    t = str(int(START.timestamp()))
    if op == "webhook_unknown_endpoint":
        url, signature = "/kit/notify/webhooks/solapi/nope/", ""
    elif op == "webhook_malformed_signature":
        signature = "t=²,v1=abc"
    elif op == "webhook_bad_signature":
        signature = f"t={t},v1={'0' * 64}"
    elif op == "webhook_ok":
        body = b"[]"
        signature = f"t={t},v1={webhook_signature(endpoint.secret, t, body)}"
    else:
        assert op == "webhook_body_not_array", op
        signature = f"t={t},v1={webhook_signature(endpoint.secret, t, body)}"
    return Client().post(
        url, body, content_type="application/json", HTTP_X_SOLAPI_SIGNATURE=signature
    )


def _middleware(op: str) -> HttpResponse:
    """`TenantMiddleware` 자체 거부 — 헤더·서브도메인 후보로."""
    Tenant.objects.create(slug="a", name="a")
    Tenant.objects.create(slug="b", name="b")
    domain = "academy.test"
    host = "testserver"
    if op == "middleware_tenant_mismatch":
        headers, host = {"X-Tenant": "a"}, f"b.{domain}"
    else:
        assert op == "middleware_tenant_forbidden", op
        headers = {"X-Tenant": "missing"}
    request = RequestFactory().get("/x", headers=headers, HTTP_HOST=host)
    request.user = AnonymousUser()
    kit = {"TENANCY": "multi", "TENANT_DOMAIN": domain}
    with override_settings(SANDCORP_KIT=kit, ALLOWED_HOSTS=["testserver", f".{domain}"]):
        return TenantMiddleware(lambda _: HttpResponse("ok"))(request)


def observe_direct(case: Case) -> dict[str, object]:
    op = case["op"]
    before = set(AuditEvent.objects.values_list("pk", flat=True))
    response: Response | HttpResponse
    if op.startswith("webhook_"):
        response = _webhook(op)
    elif op.startswith("middleware_"):
        response = _middleware(op)
    elif op == "bearer_malformed":
        response = Client().get("/api/bookings", headers={"Authorization": "Bearer junk"})
    elif op.startswith("mcp_"):
        headers = {"Authorization": "Bearer junk", "MCP-Protocol-Version": "2025-11-25"}
        if op == "mcp_origin_forbidden":
            headers = {"Origin": "https://evil.test", "MCP-Protocol-Version": "2025-11-25"}
        else:
            assert op == "mcp_bearer_malformed", op
        response = Client().post(
            "/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            "application/json",
            headers=headers,
        )
    else:
        if op == "readyz_ready":
            worker.beat("w1")
        else:
            assert op == "readyz_worker_stale", op
        response = Client().get("/readyz")
    new = AuditEvent.objects.exclude(pk__in=before).order_by("action")
    body = json.loads(response.content)
    if op.startswith("readyz_"):  # 설치한 모듈이 더하는 항목(privacy)은 이 벡터 밖이다
        body["checks"] = {k: v for k, v in body["checks"].items() if k in CORE_READY_CHECKS}
    seen: dict[str, object] = {
        "status": response.status_code,
        "body": body,
        "audit_actions": [event.action for event in new],
    }
    if op.startswith(("bearer_", "mcp_")):
        seen["headers"] = {k: v for k, v in response.items() if k.lower() == "www-authenticate"}
    return seen


@pytest.mark.django_db
@pytest.mark.parametrize("case", cases(DIRECT, {"op"}))
def test_direct(case: Case, clock: FixedClock) -> None:
    assert observe_direct(case) == case["expect"]


# --- sheets-row(줄 오류) ---

SHEETS_ROW = load("core/compat/errors/sheets-row.json")


@pytest.mark.parametrize("case", cases(SHEETS_ROW, {"cell", "column", "row", "value"}))
def test_sheets_row(case: Case) -> None:
    column = Column(case["column"]["header"], case["column"]["field"], case["column"]["type"])
    error = CellError(case["cell"]["code"], case["cell"].get("message", ""))
    found = row_error(case["row"], column, error, case["value"])
    assert {"code": error.code, "row_error": found.as_dict()} == case["expect"]
