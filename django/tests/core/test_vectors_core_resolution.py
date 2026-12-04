"""벡터 `spec/vectors/core/tenant-resolution.json` — 요청의 테넌트 문맥 해석."""

import json

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.test import RequestFactory, override_settings

from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.middleware import TenantMiddleware
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.tenancy import TOKEN_CLAIMS_ATTR, request_principal
from tests.vectors import Case, cases, load

VECTOR = load("core/tenant-resolution.json")

pytestmark = pytest.mark.django_db


def _view(request: HttpRequest) -> HttpResponse:
    """문맥 테넌트와 주체를 그대로 돌려준다."""
    tenant = current_tenant_or_none()
    principal = request_principal(request)
    return JsonResponse(
        {
            "tenant": None if tenant is None else tenant.slug,
            "principal": None
            if principal is None
            else {
                "user": principal.display,
                "kind": principal.kind,
                "via": principal.via,
                "membership": principal.membership_id is not None,
            },
        }
    )


def _world() -> dict[str, User]:
    fx = VECTOR["fixtures"]
    tenants = {
        name: Tenant.objects.create(slug=t["slug"], name=name, status=t["status"])
        for name, t in fx["tenants"].items()
    }
    users = {}
    for name, spec in fx["users"].items():
        users[name] = User.objects.create(username=name)
        for tenant, status in spec["memberships"].items():
            Membership.objects.create(tenant=tenants[tenant], user=users[name], status=status)
    return users


@pytest.mark.parametrize("case", cases(VECTOR, {"tenancy", "request"}))
def test_tenant_resolution_vector(case: Case) -> None:
    users = _world()
    given = case["request"]
    assert given.keys() <= {"token", "header", "subdomain", "session"}
    domain = VECTOR["fixtures"]["tenant_domain"]
    headers = {"X-Tenant": given["header"]} if "header" in given else {}
    host = f"{given['subdomain']}.{domain}" if "subdomain" in given else "testserver"
    request = RequestFactory().get("/", headers=headers, HTTP_HOST=host)
    request.user = users[given["session"]] if "session" in given else AnonymousUser()
    if "token" in given:
        setattr(request, TOKEN_CLAIMS_ATTR, {"tenant": given["token"]})
    kit = {"TENANCY": case["tenancy"], "TENANT_DOMAIN": domain}

    with override_settings(SANDCORP_KIT=kit, ALLOWED_HOSTS=["testserver", f".{domain}"]):
        response = TenantMiddleware(_view)(request)

    body = json.loads(response.content)
    expect = case["expect"]
    if response.status_code == 200:
        assert {"status": 200, **body} == expect
    else:
        assert {"status": response.status_code, "error": body["error"]} == expect
        assert body["message"]
    assert current_tenant_or_none() is None or case["tenancy"] == "single"
