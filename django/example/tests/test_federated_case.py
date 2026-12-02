"""데모 시나리오 — 본사 IdP 가 사번 대소문자만 다른 토큰을 보낸다(#138).

`hq-12` 가 묶인 사용자와 `HQ-12` 는 다른 주체다. MySQL 기본 collation 에서는 `HQ-12` 가 `hq-12` 의
사용자로 풀렸다. 이제 묶여 있지 않으므로 첫 연결 정책에 묻고, 정책이 못 찾으면 401 이다.
"""

import copy
from datetime import UTC, datetime
from typing import cast

import pytest
from django.conf import settings
from django.test import Client, override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"


def _api(idp: FakeIssuer, sub: str) -> int:
    token = idp.token(sub, scope="booking.read", tenant="hanbit")
    return Client().get("/api/bookings", headers={"Authorization": f"Bearer {token}"}).status_code


def test_employee_number_differing_only_in_case_is_not_the_mapped_teacher() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher-kim", "staff").user
    idp = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience="https://api.academy.test/api")
    idp.tenant_claim = "academy"
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"])["ON_FIRST_FEDERATED_LOGIN"] = (
        "booking.federated.first_federated"
    )
    clear_jwks_caches()
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with override_settings(SANDCORP_KIT=kit), use_network(idp.network), use_clock(clock):
        FederatedSubject.objects.create(iss=ISS, sub="hq-12", user=teacher, created_at=clock.now())
        assert _api(idp, "hq-12") == 200
        assert _api(idp, "HQ-12") == 401  # 정책에 `HQ-12` 사용자가 없다 — teacher-kim 이 아니다
        assert not FederatedSubject.objects.filter(sub="HQ-12").exists()
    clear_jwks_caches()
