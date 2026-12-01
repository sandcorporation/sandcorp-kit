"""`ModelToolset` — 쓰기 필드 검사, 도구 모양, create·동작 도구(spec/modules/mcp.md 「모델 도구」).

데모 예약 모델 위에 이름이 다른 묶음(`slot`)을 만들어 데모 도구와 겹치지 않게 부른다.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from booking import services
from booking.lists import BOOKINGS
from booking.models import Booking, Course, Student
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from pydantic import BaseModel, Field

from sandcorp_kit.auth.testing import install_test_keys
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.mcp.registry import registered
from sandcorp_kit.mcp.toolset import ModelAction, ModelToolset
from sandcorp_kit.perm.check import require
from tests.mcp import kit_token, post, rpc
from tests.oauth import oauth_client
from tests.people import member

SCOPES = {"read": "booking.read", "write": "booking.update"}
MCP = "https://api.academy.test/mcp"


class _Reason(BaseModel):
    reason: str = Field(min_length=1, max_length=50)


def _create(principal: Principal, values: Mapping[str, object]) -> Booking:
    require(principal, "booking.update")
    booking = Booking.objects.order_by("id").first()
    assert booking is not None
    return Booking.objects.create(
        course=booking.course, student=booking.student, memo=str(values["memo"])
    )


def _cancel(principal: Principal, pk: object, args: BaseModel | None) -> Booking:
    assert isinstance(args, _Reason)
    require(principal, "booking.update")
    booking = get_scoped(Booking, pk)
    booking.status = Booking.Status.CANCELLED
    booking.memo = args.reason
    booking.save(update_fields=["status", "memo"])
    return booking


SERVICE = SimpleNamespace(update=services.update, create=_create)
CANCEL = ModelAction("cancel", "booking.update", _cancel, args=_Reason, destructive=True)


def _toolset(**overrides: Any) -> ModelToolset:  # Any: 묶음 인자
    options: dict[str, Any] = {
        "scopes": SCOPES,
        "write_fields": ["memo", "starts_at"],
        "service": SERVICE,
        "actions": [CANCEL],
        "confirm": ["create"],
        "singular": "slot",
        "plural": "slots",
    }
    return ModelToolset(Booking, BOOKINGS, **(options | overrides))


@pytest.mark.parametrize("name", ["course", "id", "tenant", "nothing"])
def test_write_field_must_be_plain_editable_column(name: str) -> None:
    with pytest.raises(ImproperlyConfigured):
        _toolset(write_fields=[name])


def test_list_spec_of_other_model_is_rejected() -> None:
    with pytest.raises(ImproperlyConfigured, match="list_spec"):
        ModelToolset(Course, BOOKINGS, scopes=SCOPES)


@pytest.mark.parametrize("scopes", [{}, {"read": "booking.*"}, {"read": "booking.read"}])
def test_scopes_must_be_concrete(scopes: dict[str, str]) -> None:
    with pytest.raises(ImproperlyConfigured, match="scopes"):
        ModelToolset(Booking, BOOKINGS, scopes=scopes, write_fields=["memo"])


def test_tools_follow_service_and_fields() -> None:
    full = {entry.name: entry for entry in _toolset().tools()}
    assert list(full) == ["list_slots", "get_slot", "update_slot", "create_slot", "cancel_slot"]
    update: dict[str, Any] = full["update_slot"].input_schema()
    assert set(update["properties"]) == {"id", "memo", "starts_at"}
    assert update["additionalProperties"] is False
    create: dict[str, Any] = full["create_slot"].input_schema()
    assert "confirm_token" in create["properties"]
    assert full["cancel_slot"].destructive is True
    assert full["list_slots"].read_only is True
    # 쓰기 필드가 없거나 서비스에 함수가 없으면 쓰기 도구가 없다
    assert [t.name for t in _toolset(write_fields=[]).tools()] == [
        "list_slots",
        "get_slot",
        "cancel_slot",
    ]
    no_create = _toolset(service=SimpleNamespace(update=services.update), actions=[])
    assert [t.name for t in no_create.tools()] == ["list_slots", "get_slot", "update_slot"]


@pytest.mark.django_db
def test_create_with_confirm_and_action_over_mcp() -> None:
    install_test_keys()
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛")
    owner = member(hanbit, "owner", "owner")
    with with_tenant(hanbit):
        course = Course.objects.create(name="수학", instructor=owner)
        first = Booking.objects.create(
            course=course, student=Student.objects.create(name="가상 학생", phone="010")
        )
    app = oauth_client("claude", scopes=("booking.read", "booking.update"))
    token = kit_token(owner.user, app, hanbit, scope="booking.read booking.update", resource=MCP)
    claude = Client(headers={"X-Tenant": "hanbit"})

    def call(name: str, **arguments: object) -> dict[str, Any]:
        body = post(claude, rpc("tools/call", {"name": name, "arguments": arguments}), token=token)
        result: dict[str, Any] = body.json()["result"]
        return result

    with registered(*_toolset().tools()):
        asked = call("create_slot", memo="새 예약")["structuredContent"]
        assert asked["status"] == "confirm_required"
        assert asked["preview"] == {"memo": "새 예약", "starts_at": None}
        made = call("create_slot", memo="새 예약", confirm_token=asked["confirm_token"])
        assert made["isError"] is False, made
        assert made["structuredContent"]["memo"] == "새 예약"

        refused = post(
            claude,
            rpc("tools/call", {"name": "cancel_slot", "arguments": {"id": first.pk}}),
            token=token,
        ).json()
        assert refused["error"]["data"]["fields"] == {"reason": ["invalid_args"]}
        done = call("cancel_slot", id=first.pk, reason="학생 사정")["structuredContent"]
        assert (done["status"], done["memo"]) == ("cancelled", "학생 사정")
        assert call("cancel_slot", id=first.pk + 99, reason="x")["structuredContent"] == {
            "error": "not_found",
            "message": "없다",
        }
