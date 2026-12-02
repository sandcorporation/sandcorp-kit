"""데모 시나리오 — 본사 IdP 의 새 강사가 처음 앱을 연다. 같은 사번의 첫 요청 둘이 겹쳐도 통과한다.

첫 연결 정책(`ON_FIRST_FEDERATED_LOGIN`)이 사번과 같은 이름의 사용자를 돌려주고, 겹침에서 진
요청은 다시 읽어 같은 사용자를 쓴다. 다른 사용자에 묶인 사번이면 거절한다.
"""

import copy
from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast

import pytest
from booking import federated
from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, User
from django.test import Client, override_settings

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeIssuer
from sandcorp_kit.auth.tokens import AccessToken
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from tests.people import member

pytestmark = pytest.mark.django_db

ISS = "https://idp.academy.test"


def _api(idp: FakeIssuer, sub: str) -> int:
    token = idp.token(sub, scope="booking.read", tenant="hanbit")
    headers = {"Authorization": f"Bearer {token}"}
    return Client().get("/api/bookings", headers=headers).status_code


def test_new_teacher_connects_once_even_when_the_first_requests_overlap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "hq-9", "staff").user
    member(hanbit, "hq-10", "staff")
    idp = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience="https://api.academy.test/api")
    idp.tenant_claim = "academy"
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    auth = cast(dict[str, object], kit["AUTH"])
    auth["ON_FIRST_FEDERATED_LOGIN"] = "booking.federated.first_federated"
    clear_jwks_caches()
    clock = FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))
    with override_settings(SANDCORP_KIT=kit), use_network(idp.network), use_clock(clock):
        assert _api(idp, "hq-9") == 200  # 처음 — 정책이 hq-9 사용자에 묶는다
        assert FederatedSubject.objects.get(iss=ISS, sub="hq-9").user == teacher
        assert _api(idp, "hq-9") == 200  # 두 번째부터는 정책을 부르지 않는다

        original: Callable[[AccessToken], AbstractBaseUser | None] = federated.first_federated

        def overlapped(access: AccessToken) -> AbstractBaseUser | None:
            user = original(access)  # 같은 사번의 다른 요청이 먼저 행을 만들었다
            if user is not None:
                FederatedSubject.objects.create(
                    iss=ISS, sub=access.sub, user=cast(User, user), created_at=datetime.now(UTC)
                )
            return user

        monkeypatch.setattr(federated, "first_federated", overlapped)
        assert _api(idp, "hq-10") == 200  # 진 요청도 같은 사용자라서 통과
        assert FederatedSubject.objects.filter(iss=ISS, sub="hq-10").count() == 1

        # 다른 사용자에 묶인 사번이 겹치면 거절 — 이긴 쪽 사용자로 처리하지 않는다
        other: User = member(hanbit, "someone-else", "staff").user

        def wrong_user(access: AccessToken) -> AbstractBaseUser | None:
            FederatedSubject.objects.create(
                iss=ISS, sub=access.sub, user=other, created_at=datetime.now(UTC)
            )
            return original(access)

        member(hanbit, "hq-11", "staff")
        monkeypatch.setattr(federated, "first_federated", wrong_user)
        assert _api(idp, "hq-11") == 401
        assert FederatedSubject.objects.get(iss=ISS, sub="hq-11").user == other
    clear_jwks_caches()
