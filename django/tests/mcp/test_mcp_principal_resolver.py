"""MCP 주체 해석기 `MCP["PRINCIPAL_RESOLVER"]`(#128) — 입구마다(initialize·ping·tools/list·
tools/call, 단일·배치, 동기·비동기 엔드포인트) 같은 표를 돈다. 키트 `BearerMiddleware` 없이."""

from __future__ import annotations

import copy
import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, cast

import pytest
from django.conf import settings
from django.core.checks import run_checks
from django.test import override_settings
from pydantic import BaseModel

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.errors import Unauthenticated
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.signals import kit_ops_alert
from sandcorp_kit.mcp.registry import TOOLS, Tool, ToolContext
from tests.mcp_helpers import ENTRY_PATH, base_mcp, mcp_settings, rpc, send
from tests.mcp_principal import CALLS, PROBE, PROBED, RESOLVER, SECRET

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

pytestmark = pytest.mark.django_db

MCP = "https://api.academy.test/mcp"
BATCH = {"MCP-Protocol-Version": "2025-03-26"}


class _Args(BaseModel):
    n: int = 0


def _who(ctx: ToolContext, args: _Args) -> dict[str, object]:
    return {
        "sub": ctx.principal.sub,
        "via": ctx.principal.via,
        "user_id": ctx.principal.user_id,
        "scopes": sorted(ctx.principal.scopes),
        "access": ctx.access,
        "path": None if ctx.request is None else ctx.request.path,
        "app_header": None if ctx.request is None else ctx.request.headers.get("X-App-User"),
    }


READ = Tool(
    name="t_read", description="r", scope="thing.read", args=_Args, handler=_who, read_only=True
)
WRITE = Tool(name="t_write", description="w", scope="thing.write", args=_Args, handler=_who)
CONFIRM = Tool(
    name="t_confirm", description="c", scope="thing.write", args=_Args, handler=_who, confirm=True
)


@pytest.fixture(autouse=True)
def tools() -> Iterator[None]:
    CALLS.clear()
    with TOOLS.override({READ.name: READ, WRITE.name: WRITE, CONFIRM.name: CONFIRM}):
        yield


@pytest.fixture
def hanbit() -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛")


@pytest.fixture
def resolver_on(hanbit: Tenant) -> Iterator[None]:
    """해석기를 켜고, 키트 Bearer 미들웨어를 뺀다(앱이 자기 방식으로 인증한다)."""
    with mcp_settings({**base_mcp(), "PRINCIPAL_RESOLVER": RESOLVER}, [MCP]):
        middleware = [m for m in settings.MIDDLEWARE if "BearerMiddleware" not in m]
        with override_settings(MIDDLEWARE=middleware):
            yield


def _send(entry: str, body: object, user: str | None = "mina", **headers: str) -> Response:
    extra = {"X-Tenant": "hanbit", **headers}
    if user is not None:
        extra["X-App-User"] = user
    return send(entry, body, **extra)


def _call(name: str, id_: int = 1) -> dict[str, object]:
    return rpc("tools/call", {"name": name, "arguments": {}}, id_)


def _structured(body: object) -> dict[str, object]:
    result: dict[str, object] = body["result"]["structuredContent"]  # type: ignore[index]
    return result


@pytest.mark.usefixtures("resolver_on")
def test_every_method_works_without_bearer(mcp_entry: str) -> None:
    scopes = {"X-App-Scopes": "thing.read thing.write"}
    assert _send(mcp_entry, rpc("initialize"), **scopes).status_code == 200
    assert _send(mcp_entry, rpc("ping"), **scopes).json()["result"] == {}
    listed = _send(mcp_entry, rpc("tools/list"), **scopes).json()["result"]["tools"]
    assert {t["name"] for t in listed} == {"t_read", "t_write", "t_confirm"}
    called = _structured(_send(mcp_entry, _call("t_read"), **scopes).json())
    assert called["sub"] == "mina"
    assert called["via"] == "mcp"  # 해석기가 web 이라 해도 mcp 로 고정
    assert called["scopes"] == ["thing.read", "thing.write"]  # 반환값 그대로
    assert called["access"] is None  # 토큰을 읽지 않는다
    assert (
        called["path"] == ENTRY_PATH[mcp_entry] and called["app_header"] == "mina"
    )  # ToolContext.request


@pytest.mark.usefixtures("resolver_on")
def test_batch_uses_the_resolved_principal_per_request(mcp_entry: str) -> None:
    batch = [_call("t_read", 1), rpc("tools/list", id_=2), rpc("ping", id_=3)]
    response = _send(mcp_entry, batch, **BATCH, **{"X-App-Scopes": "thing.read"})
    first, listing, ping = response.json()
    assert _structured(first)["sub"] == "mina"
    assert [t["name"] for t in listing["result"]["tools"]] == ["t_read"]  # 스코프로 거른다
    assert ping["result"] == {}
    assert [ENTRY_PATH[mcp_entry]] == CALLS  # 요청당 한 번 — 배치 안 메시지마다 다시 부르지 않는다


@pytest.mark.usefixtures("resolver_on")
def test_scope_rule_still_applies_to_resolved_scopes(mcp_entry: str) -> None:
    response = _send(mcp_entry, _call("t_write"), **{"X-App-Scopes": "thing.read"})
    assert response.status_code == 403
    assert response.json()["error"]["data"]["error"] == "insufficient_scope"
    denied = AuditEvent.objects.get(kind=AuditEvent.Kind.SECURITY, action="thing.write")
    assert denied.actor_sub == "mina" and denied.via == "mcp"  # 거부 기록의 행위자도 해석기 주체


@pytest.mark.usefixtures("resolver_on")
def test_audit_actor_is_the_resolved_principal(mcp_entry: str) -> None:
    scopes = {"X-App-Scopes": "thing.write"}
    _send(mcp_entry, _call("t_write"), **scopes)
    row = AuditEvent.objects.get(action="mcp.tool.called")
    assert (row.actor_sub, row.actor_kind, row.via) == ("mina", "user", "mcp")


@pytest.mark.usefixtures("resolver_on")
def test_principal_without_user_or_tenant_is_accepted(mcp_entry: str) -> None:
    scopes = {"X-App-Scopes": "thing.read thing.write"}
    seen = _structured(_send(mcp_entry, _call("t_read"), user="service", **scopes).json())
    assert seen["user_id"] is None and seen["sub"] == "service"
    _send(mcp_entry, _call("t_write"), user="service", **scopes)  # 감사도 user_id 없이 남는다
    row = AuditEvent.objects.get(action="mcp.tool.called", target_id="t_write")
    assert row.actor_sub == "service"
    asked = _structured(_send(mcp_entry, _call("t_confirm"), user="service", **scopes).json())
    assert asked["status"] == "confirm_required"  # 확인 토큰은 클라이언트·sub 로 묶인다


@pytest.fixture
def bori() -> Tenant:
    return Tenant.objects.create(slug="bori", name="보리")


def _tenant_bodies() -> list[tuple[str, object]]:
    return [("single", _call("t_read")), ("batch", [_call("t_read", 1), _call("t_write", 2)])]


@pytest.mark.usefixtures("resolver_on")
@pytest.mark.parametrize(("shape", "body"), _tenant_bodies())
def test_principal_of_another_tenant_is_closed(
    mcp_entry: str, shape: str, body: object, hanbit: Tenant, bori: Tenant
) -> None:
    """해석기 주체의 `tenant_id` 가 요청 테넌트 문맥과 다르면 닫는다 — 키트 Bearer 경로가 다른
    테넌트 멤버를 `tenant_forbidden`(403)·보안 기록으로 거부하는 것과 같다. 도구는 안 돈다."""
    headers = {"X-App-Scopes": "thing.read thing.write", "X-App-Tenant": bori.pk}
    extra = BATCH if shape == "batch" else {}
    response = _send(mcp_entry, body, **extra, **headers)  # 문맥은 X-Tenant: hanbit
    assert response.status_code == 403
    assert response.json()["error"] == "tenant_forbidden"
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()
    row = AuditEvent.objects.get(kind=AuditEvent.Kind.SECURITY, action="tenant.resolve")
    assert row.meta["reason"] == "tenant_forbidden"


@pytest.mark.usefixtures("resolver_on")
@pytest.mark.parametrize(("shape", "body"), _tenant_bodies())
def test_principal_of_the_same_tenant_is_accepted(
    mcp_entry: str, shape: str, body: object, hanbit: Tenant
) -> None:
    headers = {"X-App-Scopes": "thing.read thing.write", "X-App-Tenant": hanbit.pk}
    extra = BATCH if shape == "batch" else {}
    response = _send(mcp_entry, body, **extra, **headers)
    assert response.status_code == 200
    assert not AuditEvent.objects.filter(kind=AuditEvent.Kind.SECURITY).exists()


@pytest.mark.usefixtures("resolver_on")
@pytest.mark.parametrize(("shape", "body"), _tenant_bodies())
def test_principal_with_tenant_but_no_request_tenant_is_closed(
    mcp_entry: str, shape: str, body: object, bori: Tenant
) -> None:
    """요청에 테넌트 문맥이 없는데 주체가 테넌트를 주장하면 닫는다(Bearer 주체는 문맥 밖에서
    테넌트를 갖지 않는다)."""
    scopes = {"X-App-Scopes": "thing.read thing.write", "X-App-Tenant": bori.pk}
    extra = BATCH if shape == "batch" else {}
    with mcp_settings({**base_mcp(), "PRINCIPAL_RESOLVER": RESOLVER}, [MCP]):
        response = send(mcp_entry, body, **extra, **{"X-App-User": "mina", **scopes})
    assert response.status_code == 403
    assert response.json()["error"] == "tenant_forbidden"
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()


@pytest.mark.usefixtures("resolver_on")
@pytest.mark.parametrize(("shape", "body"), _tenant_bodies())
def test_principal_without_tenant_is_accepted_in_any_context(
    mcp_entry: str, shape: str, body: object, hanbit: Tenant
) -> None:
    """주체에 `tenant_id` 가 없으면(서비스 주체 등) 문맥이 있든 없든 통과 — 대조할 값이 없다."""
    scopes = {"X-App-Scopes": "thing.read thing.write"}
    extra = BATCH if shape == "batch" else {}
    assert _send(mcp_entry, body, **extra, **scopes).status_code == 200
    with mcp_settings({**base_mcp(), "PRINCIPAL_RESOLVER": RESOLVER}, [MCP]):
        response = send(mcp_entry, body, **extra, **{"X-App-User": "mina", **scopes})
    assert response.status_code == 200


@pytest.mark.usefixtures("resolver_on")
@pytest.mark.parametrize(
    "body", [rpc("initialize"), rpc("ping"), rpc("tools/list"), _call("t_read")]
)
def test_kit_error_response_is_used_as_is(mcp_entry: str, body: dict[str, object]) -> None:
    missing = _send(mcp_entry, body, user=None)
    expected = Unauthenticated("앱 로그인이 필요하다").response()
    assert missing.status_code == expected.status_code == 401
    assert missing.content == expected.content
    blocked = _send(mcp_entry, body, user="blocked")
    assert blocked.status_code == 403 and blocked.json()["error"] == "forbidden"


@pytest.mark.usefixtures("resolver_on")
@pytest.mark.parametrize("user", ["boom", "wrong-type"])
def test_other_failures_become_a_fixed_error_response(
    mcp_entry: str, user: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        batch = _send(mcp_entry, [_call("t_read")], user=user, **BATCH)
        single = _send(mcp_entry, _call("t_read"), user=user)
    for response in (batch, single):
        assert response.status_code == 500
        assert response.json()["error"] == "internal_error"  # 전파돼 500 HTML 이 되지 않는다
        assert SECRET not in response.content.decode()
    assert not AuditEvent.objects.filter(action="mcp.tool.called").exists()  # 도구는 실행 안 됨
    assert (
        SECRET not in caplog.text
    )  # 예외 문장(앱이 자격 증명을 섞었을 수 있다)은 로그에 안 남는다
    assert "RuntimeError" in caplog.text or user == "wrong-type"


@pytest.mark.usefixtures("resolver_on")
def test_front_checks_run_before_the_resolver(mcp_entry: str) -> None:
    assert _send(mcp_entry, rpc("ping"), user=None, Origin="https://evil.test").status_code == 403
    assert (
        _send(mcp_entry, rpc("ping"), user=None, **{"MCP-Protocol-Version": "1999"}).status_code
        == 400
    )
    assert CALLS == []  # 해석기는 앞단 검사를 지난 요청에서만 불린다


@pytest.mark.usefixtures("resolver_on")
def test_bad_resolver_path_closes_with_alert(mcp_entry: str) -> None:
    alerts: list[object] = []

    def listen(**kwargs: object) -> None:
        alerts.append(kwargs["boundary"])

    kit_ops_alert.connect(listen)
    try:
        kit = copy.deepcopy(settings.SANDCORP_KIT)
        cast(dict[str, object], kit["MCP"])["PRINCIPAL_RESOLVER"] = "nope.missing.resolve"
        with override_settings(SANDCORP_KIT=kit):
            response = _send(mcp_entry, rpc("ping"))
            errors = [m.id for m in run_checks() if m.id == "kit_mcp.E003"]
    finally:
        kit_ops_alert.disconnect(listen)
    assert response.status_code == 500 and response.json()["error"] == "internal_error"
    assert alerts == ["http"]  # 키트 Bearer 경로로 되돌아가지 않고 닫는다
    assert "kit_mcp.E003" in errors


def test_without_resolver_behavior_is_unchanged(mcp_entry: str) -> None:
    response = send(mcp_entry, rpc("ping"))  # 설정 없음 — 토큰 없으면 401 그대로
    assert response.status_code == 401
    assert response.json()["error"] == "unauthenticated"
    assert "WWW-Authenticate" in response.headers


def test_bearer_checks_are_not_run_when_resolver_is_set(mcp_entry: str, hanbit: Tenant) -> None:
    """해석기가 켜지면 `kit_access_token` 이 있어도 읽지 않는다(`aud` 검사도 건너뜀)."""
    PROBED.clear()
    mcp = {**base_mcp(), "PRINCIPAL_RESOLVER": PROBE}
    with mcp_settings(mcp, [MCP]):
        response = send(mcp_entry, rpc("ping"), **{"X-Tenant": "hanbit"})
    assert response.status_code == 200 and PROBED == ["absent"]


def test_check_accepts_valid_and_rejects_bad_values() -> None:
    def ids(value: object) -> list[str]:
        kit = copy.deepcopy(settings.SANDCORP_KIT)
        cast(dict[str, object], kit["MCP"])["PRINCIPAL_RESOLVER"] = value
        with override_settings(SANDCORP_KIT=kit):
            return [m.id for m in run_checks() if m.id == "kit_mcp.E003"]

    assert ids(RESOLVER) == []
    assert ids("tests.mcp.test_mcp_principal_resolver.CALLS") == ["kit_mcp.E003"]  # 부를 수 없는 값
    assert ids(5) == ["kit_mcp.E003"]
    assert ids("") == ["kit_mcp.E003"]
