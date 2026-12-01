"""시각·식별자 주입 — 키트 코드의 시각은 `Clock`, 식별자·난수는 `Ids` 에서(#65)."""

from datetime import UTC, datetime

import pytest

from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.ids import SeededIds, new_ulid, token_hex, token_urlsafe, use_ids
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.models import RoleAssignment
from tests.people import member

PAST = datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)
PRINCIPAL = Principal(iss="kit:session", sub="7", kind="user", via="api", display="teacher")


@pytest.mark.django_db
def test_audit_at_follows_kit_clock() -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with (
        use_clock(FixedClock(PAST)),
        with_tenant(tenant),
        audit_context(PRINCIPAL, request_id="req-clock"),
    ):
        record_change(
            "tenant.update",
            target_type="tenant",
            target_id=tenant.pk,
            changes={"name": ["옛", "새"]},
        )
    event = AuditEvent.objects.get(request_id="req-clock")
    assert event.at == PAST


@pytest.mark.django_db
def test_role_granted_at_follows_kit_clock() -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with use_clock(FixedClock(PAST)):
        m = member(tenant, "kim", "owner")
    assert RoleAssignment.objects.get(membership=m).granted_at == PAST


def test_ulid_time_part_follows_kit_clock_and_random_part_follows_ids() -> None:
    with use_clock(FixedClock(PAST)), use_ids(SeededIds("a")):
        first = new_ulid()
    with use_clock(FixedClock(PAST)), use_ids(SeededIds("a")):
        again = new_ulid()
    with use_clock(FixedClock(datetime(2021, 1, 1, tzinfo=UTC))), use_ids(SeededIds("a")):
        later = new_ulid()
    assert len(first) == 26 and first == again
    assert first[:10] < later[:10] and first[10:] == later[10:]


def test_tokens_come_from_ids() -> None:
    with use_ids(SeededIds("b")):
        a = (token_hex(8), token_urlsafe(16))
    with use_ids(SeededIds("b")):
        b = (token_hex(8), token_urlsafe(16))
    assert a == b and len(a[0]) == 16 and "=" not in a[1]
