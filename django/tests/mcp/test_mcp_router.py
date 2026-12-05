"""MCP Router 길(#311) — 메서드·CSRF 면제, async 길의 보안 오류, 여러 마운트의 주소 점검."""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import ModuleType

import pytest
from django.core.checks import run_checks
from django.test import Client, override_settings
from django.urls import include, path
from ninja import NinjaAPI

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.api import install
from sandcorp_kit.core.errors import TenantForbidden
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.reverse import kit_namespaces
from sandcorp_kit.mcp import http
from tests.mcp_helpers import ENTRY_PATH, app_mcp, base_mcp, mcp_settings, rpc, send_as

ONE = NinjaAPI(urls_namespace="mcp-one", docs_url=None)
install(ONE)
ONE.add_router("", http.router())
TWO = NinjaAPI(urls_namespace="mcp-two", docs_url=None)
install(TWO)
TWO.add_router("", http.router("rpc"))
MOUNTED_TWICE = ModuleType("kit_mcp_mounted_twice")
MOUNTED_TWICE.urlpatterns = [  # type: ignore[attr-defined]
    path("", ONE.urls),
    path("o/", include(([path("v2/", TWO.urls)], "outer"))),
]


@pytest.fixture
def hanbit() -> Iterator[None]:
    Tenant.objects.create(slug="hanbit", name="한빛")
    with app_mcp():
        yield


@pytest.mark.django_db
@pytest.mark.parametrize("entry", ["sync", "async"])
def test_post_is_csrf_exempt_and_other_methods_answer_405(hanbit: None, entry: str) -> None:
    client = Client(enforce_csrf_checks=True)
    headers = {"X-Tenant": "hanbit", "X-App-User": "mina", "X-App-Scopes": ""}
    posted = client.post(
        ENTRY_PATH[entry], json.dumps(rpc("ping")), "application/json", headers=headers
    )
    assert (posted.status_code, posted.json()["result"]) == (200, {})
    for method in ("get", "delete", "put"):
        refused = getattr(client, method)(ENTRY_PATH[entry], headers=headers)
        assert (refused.status_code, refused["Allow"], refused.content) == (405, "POST", b"")


@pytest.mark.django_db
@pytest.mark.parametrize("entry", ["sync", "async"])
def test_a_security_error_is_answered_and_recorded(
    hanbit: None, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """async 연산의 오류를 이벤트 루프에서 답하면 보안 기록(DB)이 실패한다."""

    def refuse(request: object) -> None:
        raise TenantForbidden("남의 테넌트")

    monkeypatch.setattr(http, "_principal", refuse)
    response = send_as(entry, rpc("ping"))
    assert (response.status_code, response.json()["error"]) == (403, "tenant_forbidden")
    recorded = AuditEvent.objects.get(kind=AuditEvent.Kind.SECURITY)
    assert (recorded.action, recorded.meta["path"]) == ("tenant.resolve", ENTRY_PATH[entry])


def test_check_looks_at_every_mount_under_any_namespace() -> None:
    def warned(resource_path: str) -> int:
        resource = f"https://api.academy.test{resource_path}"
        mcp = {**base_mcp(), "RESOURCE": resource}
        mcp.pop("PRINCIPAL_RESOLVER", None)
        with mcp_settings(mcp, [resource]):
            return sum(m.id == "kit_mcp.W003" for m in run_checks())

    with override_settings(ROOT_URLCONF=MOUNTED_TWICE):
        assert kit_namespaces("kit-mcp") == ["mcp-one", "outer:mcp-two"]
        assert warned("/mcp") == 1  # /o/v2/rpc 가 밖
        assert warned("/o/v2") == 1  # /mcp 가 밖
        assert warned("/other") == 2
