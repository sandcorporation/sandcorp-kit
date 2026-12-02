"""데모 시나리오 — `typ=JWT` 로 액세스 토큰을 내는 본사 IdP(`TRUSTED_ISSUERS[i]["typ"]`).

그 IdP 의 토큰은 허용 값을 적어 준 발급자에서만 통한다. 기본 설정(`at+jwt`)이나 허용 목록에 없는
`typ`(예: ID 토큰 `id+jwt`)은 같은 토큰이라도 401 이다.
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
AUD = "https://api.academy.test/api"


def _kit(**issuer_extra: object) -> dict[str, object]:
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    auth = cast(dict[str, object], kit["AUTH"])
    cast(list[dict[str, object]], auth["TRUSTED_ISSUERS"])[0].update(issuer_extra)
    return kit


def test_idp_that_marks_access_tokens_jwt_is_accepted_only_when_the_app_lists_it() -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher", "owner")
    FederatedSubject.objects.create(
        iss=ISS, sub="hq-7", user=teacher.user, created_at=datetime.now(UTC)
    )
    idp = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience=AUD, tenant_claim="academy")
    clear_jwks_caches()
    with use_network(idp.network), use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        bearer = {
            "Authorization": "Bearer "
            + idp.token("hq-7", scope="booking.read", typ="JWT", tenant="hanbit")
        }
        with override_settings(SANDCORP_KIT=_kit()):
            assert Client().get("/api/bookings", headers=bearer).status_code == 401
        with override_settings(SANDCORP_KIT=_kit(typ=["at+jwt", "JWT"])):
            assert Client().get("/api/bookings", headers=bearer).status_code == 200
            other = idp.token("hq-7", scope="booking.read", typ="id+jwt", tenant="hanbit")
            assert (
                Client()
                .get("/api/bookings", headers={"Authorization": "Bearer " + other})
                .status_code
                == 401
            )
    clear_jwks_caches()


def test_idp_that_never_sets_nbf_is_not_held_to_it() -> None:
    """`nbf` 를 안 넣거나 시계가 어긋난 IdP 는 `check_nbf: false` 로 그 검사를 끈다."""
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher", "owner")
    FederatedSubject.objects.create(
        iss=ISS, sub="hq-7", user=teacher.user, created_at=datetime.now(UTC)
    )
    idp = FakeIssuer(ISS, ISS + "/.well-known/jwks.json", audience=AUD, tenant_claim="academy")
    clear_jwks_caches()
    with use_network(idp.network), use_clock(FixedClock(datetime(2026, 3, 1, 9, 0, tzinfo=UTC))):
        future = int(datetime(2026, 3, 1, 10, 0, tzinfo=UTC).timestamp())
        token = idp.token("hq-7", scope="booking.read", tenant="hanbit", nbf=future)
        bearer = {"Authorization": "Bearer " + token}
        with override_settings(SANDCORP_KIT=_kit()):
            assert Client().get("/api/bookings", headers=bearer).status_code == 401
        with override_settings(SANDCORP_KIT=_kit(check_nbf=False)):
            assert Client().get("/api/bookings", headers=bearer).status_code == 200
    clear_jwks_caches()
