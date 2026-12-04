"""보안 기록 — 별도 연결, 같은 거부 1건, 업무 롤백 뒤에도 남음(PostgreSQL·MySQL)."""

import pytest
from booking.models import Student
from django.db import connection, connections, transaction
from django.utils.connection import ConnectionDoesNotExist

from sandcorp_kit.audit import chain
from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.security import SECURITY_ALIAS, deny, record_security
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

PRINCIPAL = Principal(iss="kit:session", sub="7", kind="user", via="api", display="teacher")
needs_server_db = pytest.mark.skipif(
    connection.vendor == "sqlite", reason="SQLite 는 보안 기록을 같은 연결에 쓴다"
)


@pytest.mark.django_db
def test_same_denial_in_one_context_is_recorded_once() -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with with_tenant(tenant), audit_context(PRINCIPAL, request_id="req-dup") as ctx:
        kim = Student.objects.create(name="가상 학생", phone="010-0000-0001")
        first = deny("booking.confirm", target=kim)
        deny("booking.confirm", target=kim)
        record_security("booking.confirm", "rule")
    assert isinstance(first, InsufficientScope) and first.status == 403
    assert ctx.security_seen == {("booking.confirm", "scope"), ("booking.confirm", "rule")}
    rows = AuditEvent.objects.filter(request_id="req-dup", kind="security").order_by("at")
    assert [(r.action, r.meta["reason"], r.result) for r in rows] == [
        ("booking.confirm", "scope", "denied"),
        ("booking.confirm", "rule", "denied"),
    ]
    assert (rows[0].target_type, rows[0].target_id) == ("student", str(kim.pk))
    assert (rows[0].tenant_id, rows[0].via, rows[0].actor_sub) == (tenant.pk, "api", "7")


@needs_server_db
@pytest.mark.django_db(transaction=True)
def test_denial_survives_rollback_of_business_transaction() -> None:
    tenant = Tenant.objects.create(slug="hanbit", name="한빛")
    with (
        with_tenant(tenant),
        audit_context(PRINCIPAL, request_id="req-rb"),
        pytest.raises(InsufficientScope),
        transaction.atomic(),
    ):
        Student.objects.create(name="가상 학생", phone="010-0000-0001")
        raise deny("booking.confirm")
    with with_tenant(tenant):
        assert not Student.objects.exists()
    assert not AuditEvent.objects.filter(kind="change").exists()
    security = AuditEvent.objects.get(request_id="req-rb")
    assert (security.kind, security.action, security.tenant_id) == (
        "security",
        "booking.confirm",
        tenant.pk,
    )
    assert security.chain == f"security:{tenant.pk}" and security.chain_seq == 1
    assert [brk for _, _, brk in chain.verify()] == [None]
    # 쓰기마다 연 연결은 닫고 지운다.
    with pytest.raises(ConnectionDoesNotExist):
        connections[SECURITY_ALIAS]


def test_log_eraser_lives_only_in_testing_module() -> None:
    """보안 기록을 지우는 함수는 운영 모듈에 없다(#67-2)."""
    from sandcorp_kit.audit import security, testing

    assert not hasattr(security, "forget_committed_security_log")
    assert callable(testing.forget_committed_security_log)
