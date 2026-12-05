"""코어 HTTP(spec/openapi/core.yaml, `ninja` extra) — 상태 검사와 운영 설정.

`api.add_router("", health_router())`·`api.add_router("kit/ops/", ops_router(<요청 → 주체>))`.

| 길 | 동작 |
|---|---|
| `GET·HEAD healthz` | 프로세스가 요청을 받는지만 — DB 등 바깥 상태는 보지 않는다 |
| `GET·HEAD readyz` | `core.health.readiness` — 하나라도 나쁘면 503 |
| `GET settings` | `core.ops.list_settings` — 요청 테넌트의 값·출처. `read_scope` 없으면 숨김 |
| `PATCH settings` `{"values": {이름: 값}, "reason"?, "tenant"?}` | `core.ops.update_ops_settings` |

`tenant` 를 빼면 요청의 테넌트 문맥, slug 를 주면 그 테넌트, `null` 이면 전역 값이다. 판정(쓰기
행렬)은 서비스 함수가 한다.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from django.apps import apps
from django.http import HttpRequest
from ninja import Router
from ninja.responses import Status
from pydantic import ConfigDict, Field, WithJsonSchema, field_validator

from sandcorp_kit.core import ops
from sandcorp_kit.core.api import (
    REQUEST_ID_HEADER,
    TENANT_HEADER,
    JsonBody,
    KitCoreError,
    KitIn,
    KitOut,
    PrincipalOf,
    field_error,
    headers,
    kit_router,
    object_body,
    seal,
)
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.health import readiness
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

_Values = Annotated[Any, WithJsonSchema({"type": "object", "additionalProperties": True})]
_Reason = Annotated[Any, WithJsonSchema({"type": "string"})]
_TenantSlug = Annotated[Any, WithJsonSchema({"type": ["string", "null"]})]
_Checks = Annotated[
    dict[str, str],
    WithJsonSchema(
        {
            "type": "object",
            "properties": {
                "db": {"enum": ["ok", "down"]},
                "outbox": {"type": "string", "description": "ok 또는 backlog:<건수>"},
                "worker": {"enum": ["ok", "stale"]},
                "ops": {"enum": ["ok", "not_migrated"]},
            },
            "additionalProperties": {"type": "string"},
        }
    ),
]


class KitHealth(KitOut):
    status: Literal["ok"]


class KitReady(KitOut):
    status: Literal["ok", "unavailable"]
    checks: _Checks


class KitOpsSettingsPatchIn(KitIn):
    # 칸마다 지금 문장으로 거부하려고 검사를 validator 에 둔다 — 필수는 문서에 따로 적는다.
    model_config = ConfigDict(extra="forbid", json_schema_extra={"required": ["values"]})

    values: _Values = Field(None, validate_default=True)
    reason: _Reason = ""
    tenant: _TenantSlug = None

    @field_validator("values")
    @classmethod
    def _non_empty_object(cls, values: object) -> object:
        if not isinstance(values, dict) or not values:
            raise field_error("required", "values 객체가 필요하다")
        return values

    @field_validator("reason")
    @classmethod
    def _reason_text(cls, reason: object) -> object:
        if not isinstance(reason, str):
            raise field_error("invalid", "reason 은 글이다")
        return reason

    @field_validator("tenant")
    @classmethod
    def _slug(cls, tenant: object) -> object:
        if tenant is not None and not isinstance(tenant, str):
            raise field_error("invalid", "tenant 는 slug 다")
        return tenant


class KitOpsSetting(KitOut):
    name: str
    label: str
    scope: str
    kind: dict[str, Any]
    value: Any
    source: str | None
    hidden: bool


class KitOpsSettings(KitOut):
    tenant: str | None
    settings: list[KitOpsSetting]


class KitOpsSettingsWritten(KitOut):
    tenant: str | None
    version: int
    values: dict[str, Any]


def health_router() -> Router:
    routes = kit_router("kit-health")

    @routes.get(
        "healthz",
        auth=None,
        throttle=[],
        response={200: KitHealth},
        operation_id="healthz",
        url_name="kit-healthz",
        summary="프로세스 생존(바깥 상태를 보지 않는다)",
    )
    def healthz(request: HttpRequest) -> dict[str, str]:
        return {"status": "ok"}

    @routes.get(
        "readyz",
        auth=None,
        throttle=[],
        response={200: KitReady, 503: KitReady},
        operation_id="readyz",
        url_name="kit-readyz",
        summary="준비 — DB·Outbox 적체·워커 박동",
    )
    def readyz(request: HttpRequest) -> Status[dict[str, object]]:
        ready, checks = readiness()
        status = "ok" if ready else "unavailable"
        return Status(200 if ready else 503, {"status": status, "checks": checks})

    # `HEAD` 는 문서에 싣지 않는 따로 연산이다 — 한 연산에 메서드 둘이면 `operationId` 가 겹친다.
    @routes.api_operation(
        ["HEAD"],
        "healthz",
        auth=None,
        throttle=[],
        response={200: KitHealth},
        operation_id="healthzHead",
        url_name="kit-healthz",
        include_in_schema=False,
    )
    def healthz_head(request: HttpRequest) -> dict[str, str]:
        return healthz(request)

    @routes.api_operation(
        ["HEAD"],
        "readyz",
        auth=None,
        throttle=[],
        response={200: KitReady, 503: KitReady},
        operation_id="readyzHead",
        url_name="kit-readyz",
        include_in_schema=False,
    )
    def readyz_head(request: HttpRequest) -> Status[dict[str, object]]:
        return readyz(request)

    return seal(routes)


def _tenant(payload: KitOpsSettingsPatchIn) -> Tenant | None:
    if "tenant" not in payload.model_fields_set:
        return current_tenant()
    if payload.tenant is None:
        return None
    tenant = Tenant.objects.filter(slug=payload.tenant).first()
    if tenant is None:
        raise NotFound("테넌트가 없다")
    return tenant


def _reader(principal: Principal) -> Callable[[str], bool]:
    """`read_scope` 판정. perm 이 없으면 판정할 수 없으니 숨긴다."""
    if not apps.is_installed("sandcorp_kit.perm"):
        return lambda scope: False
    from sandcorp_kit.perm.check import check

    return lambda scope: bool(check(principal, scope))


def ops_router(principal_of: PrincipalOf) -> Router:
    routes = kit_router("kit-ops")

    @routes.get(
        "settings",
        auth=principal_of,
        throttle=[],
        response={200: KitOpsSettings, **dict.fromkeys((401, 403, 404), KitCoreError)},
        operation_id="listOpsSettings",
        url_name="kit-ops-settings",
        summary="운영 설정 — 요청 테넌트의 값·출처",
        openapi_extra=headers(TENANT_HEADER, REQUEST_ID_HEADER),
    )
    def list_settings(request: HttpRequest) -> dict[str, object]:
        principal: Principal = request.auth  # type: ignore[attr-defined]  # `auth` 결과
        tenant = current_tenant_or_none()
        if tenant is not None and principal.tenant_id not in (None, tenant.pk):
            raise NotFound("테넌트가 없다")
        return {
            "tenant": None if tenant is None else tenant.slug,
            "settings": ops.list_settings(tenant, can_read=_reader(principal)),
        }

    @routes.patch(
        "settings",
        auth=principal_of,
        throttle=[],
        response={
            200: KitOpsSettingsWritten,
            **dict.fromkeys((400, 401, 403, 404, 409, 501, 503), KitCoreError),
        },
        operation_id="updateOpsSettings",
        url_name="kit-ops-settings",
        summary="운영 설정 값 바꾸기 — 하나라도 틀리면 아무것도 안 바꾼다",
        openapi_extra=headers(TENANT_HEADER, REQUEST_ID_HEADER),
    )
    def update_settings(
        request: HttpRequest, payload: JsonBody[KitOpsSettingsPatchIn] = object_body()
    ) -> dict[str, object]:
        principal: Principal = request.auth  # type: ignore[attr-defined]
        tenant = _tenant(payload)
        row = ops.update_ops_settings(
            principal, payload.values, tenant=tenant, reason=payload.reason
        )
        return {
            "tenant": None if tenant is None else tenant.slug,
            "version": row.version,
            "values": {name: row.values.get(name) for name in sorted(payload.values)},
        }

    return seal(routes)
