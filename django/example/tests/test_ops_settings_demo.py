"""데모 시나리오 — 운영 설정. 운영자는 관리 명령으로 전역 기본값을, 학원 원장은 화면(PATCH)으로
자기 학원의 예약 취소 마감을 바꾼다. 누가 언제 무엇을 바꿨는지 이력·감사에 남는다."""

import json
from io import StringIO

import pytest
from django.core.management import call_command

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.models import OpsSettingChange, OpsSettings, Tenant
from tests.people import login, member

pytestmark = pytest.mark.django_db
NAME = "booking.cancel_deadline_hours"


def test_operator_sets_default_and_director_overrides_for_academy() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    call_command(
        "kit_ops", "set", f"{NAME}=48", is_global=True, reason="전 학원 기본", stdout=StringIO()
    )

    director = login(member(hanbit, "director", "owner"))
    response = director.patch(
        "/kit/ops/settings",
        json.dumps({"values": {NAME: 12}, "reason": "주말반 마감 당김"}),
        "application/json",
        headers={"X-Tenant": "hanbit"},
    )
    assert response.status_code == 200, response.content
    assert OpsSettings.objects.get(scope_key="*").values == {NAME: 48}
    assert OpsSettings.objects.get(scope_key=hanbit.pk).values == {NAME: 12}

    # 강사는 못 바꾼다
    teacher = login(member(hanbit, "teacher", "staff"))
    refused = teacher.patch(
        "/kit/ops/settings",
        json.dumps({"values": {NAME: 1}}),
        "application/json",
        headers={"X-Tenant": "hanbit"},
    )
    assert refused.status_code == 403

    history = [(c.scope_key, c.after, c.via) for c in OpsSettingChange.objects.order_by("id")]
    assert history == [("*", 48, "cli"), (hanbit.pk, 12, "web")]
    assert AuditEvent.objects.filter(action="core.ops_setting.update").count() == 2
