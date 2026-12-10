"""`kit_perm` 단위 — 역할 동기화·실효 스코프·판단·감사 기록·owner 동시 강등."""

import threading
from collections.abc import Callable

import pytest
from booking.models import Course
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings

from sandcorp_kit.audit.context import audit_context
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, Unauthenticated
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.tenancy import set_request_principal
from sandcorp_kit.perm import roles
from sandcorp_kit.perm.check import ALLOWED, Denied, check, require, require_scope
from sandcorp_kit.perm.conf import declared_roles
from sandcorp_kit.perm.effective import delegated_scopes, membership_scopes, with_scopes
from sandcorp_kit.perm.models import Role
from sandcorp_kit.perm.signals import role_changed
from sandcorp_kit.perm.sync import sync_roles
from tests import event_compat
from tests.people import member


def _user(m: Membership, scopes: frozenset[str] | None = None) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk) if scopes is None else scopes,
        display=m.user.get_username(),
    )


@pytest.fixture
def hanbit(db: None) -> Tenant:
    return Tenant.objects.create(slug="hanbit", name="한빛 수학학원")


# 역할 선언·동기화 -------------------------------------------------------------


@pytest.mark.django_db
def test_migrate_syncs_declared_roles() -> None:
    got = {r.key: (r.system, r.scopes) for r in Role.objects.filter(tenant__isnull=True)}
    assert got["owner"] == (True, ["*"])
    assert got["viewer"] == (True, ["booking.read"])
    assert set(got) == {
        "owner",
        "admin",
        "staff",
        "viewer",
        "counselor",
        "registrar",
        "inquiry_desk",
    }


@pytest.mark.django_db
def test_sync_keeps_undeclared_role_while_assigned(hanbit: Tenant) -> None:
    kit = {**settings.SANDCORP_KIT, "PERM": {"ROLES": {"tutor": {"scopes": ["booking.read"]}}}}
    with override_settings(SANDCORP_KIT=kit):
        sync_roles()
        member(hanbit, "kim", "tutor")
        Role.objects.create(key="ghost", name="ghost")
    sync_roles()
    keys = set(Role.objects.filter(tenant__isnull=True).values_list("key", flat=True))
    assert "tutor" in keys and "ghost" not in keys
    assert Role.objects.get(key="viewer").scopes == ["booking.read"]


@pytest.mark.parametrize(
    "roles_setting",
    [
        {"owner": {"scopes": ["booking.*"]}},
        {"admin": {"scopes": ["Booking.read"]}},
        {"Bad-Key": {"scopes": []}},
    ],
)
def test_bad_declaration_is_a_config_error(roles_setting: dict[str, object]) -> None:
    with (
        override_settings(SANDCORP_KIT={"PERM": {"ROLES": roles_setting}}),
        pytest.raises(ImproperlyConfigured),
    ):
        declared_roles()


# 실효 스코프 -----------------------------------------------------------------


@pytest.mark.django_db
def test_session_scopes_are_union_of_roles(hanbit: Tenant) -> None:
    m = member(hanbit, "kim", "staff", "viewer")
    assert membership_scopes(m.pk) == {
        "booking.read",
        "booking.update",
        "audit.read",
        "payments.pay",
        "payments.read",
        "commerce.order",
        "documents.issue",
        "documents.read",
    }
    m.status = Membership.Status.DISABLED
    m.save()
    assert membership_scopes(m.pk) == frozenset()


@pytest.mark.django_db
def test_role_of_other_tenant_gives_nothing(hanbit: Tenant) -> None:
    byeol = Tenant.objects.create(slug="byeol", name="별")
    m = member(hanbit, "kim")
    foreign = Role.objects.create(tenant=byeol, key="clerk", name="c", scopes=["booking.*"])
    m.kit_roles.create(role=foreign)
    assert membership_scopes(m.pk) == frozenset()


@pytest.mark.django_db
def test_token_cannot_widen_role(hanbit: Tenant) -> None:
    m = member(hanbit, "kim", "viewer")
    assert delegated_scopes(["booking.*", "student.*"], m.pk) == {"booking.read"}
    m.kit_roles.all().delete()
    assert delegated_scopes(["booking.*"], m.pk) == frozenset()


@pytest.mark.django_db
def test_non_session_principal_keeps_its_scopes(hanbit: Tenant) -> None:
    client = Principal(iss="https://issuer.test", sub="c1", kind="client", via="api")
    assert with_scopes(client) is client
    assert check(client, "booking.read") == Denied("scope")


# 판단 ------------------------------------------------------------------------


@pytest.mark.django_db
def test_check_scope_then_tenant(hanbit: Tenant) -> None:
    byeol = Tenant.objects.create(slug="byeol", name="별")
    with with_tenant(byeol):
        course = Course.objects.create(name="수학")
    p = _user(member(hanbit, "kim", "admin"))
    assert check(p, "course.update") is ALLOWED
    assert check(p, "course.update", course) == Denied("tenant")
    assert check(p, "payment.refund", course) == Denied("scope")
    assert not Denied("scope")


@pytest.mark.django_db
def test_require_records_each_denial(hanbit: Tenant) -> None:
    p = _user(member(hanbit, "kim", "viewer"))
    with with_tenant(hanbit), audit_context(p, request_id="req-req"):
        require(p, "booking.read")
        with pytest.raises(InsufficientScope):
            require(p, "booking.update")
        with pytest.raises(InsufficientScope):
            require(p, "booking.update")  # 같은 문맥의 같은 거부는 1건
    rows = AuditEvent.objects.filter(request_id="req-req")
    assert [(r.action, r.meta["reason"]) for r in rows] == [("booking.update", "scope")]


def _view(request: HttpRequest, n: int) -> HttpResponse:
    return HttpResponse(str(n))


@pytest.mark.django_db
def test_require_scope_decorator(hanbit: Tenant) -> None:
    guarded: Callable[..., HttpResponse] = require_scope("booking.update")(_view)
    request = RequestFactory().get("/")
    set_request_principal(request, None)
    with pytest.raises(Unauthenticated):
        guarded(request, 1)
    set_request_principal(request, _user(member(hanbit, "kim", "viewer")))
    with with_tenant(hanbit), pytest.raises(InsufficientScope):
        guarded(request, 1)
    set_request_principal(request, _user(member(hanbit, "lee", "staff")))
    with with_tenant(hanbit):
        assert guarded(request, 7).content == b"7"
    with pytest.raises(ValueError):
        require_scope("booking.*")


# 감사·이벤트 -----------------------------------------------------------------


@pytest.mark.django_db
def test_role_changes_are_audited_and_signalled(hanbit: Tenant) -> None:
    boss = _user(member(hanbit, "boss", "owner"))
    kim = member(hanbit, "kim", "viewer")
    seen: list[tuple[str, str]] = []

    def on_change(change: str, role: str, **_: object) -> None:
        seen.append((change, role))

    role_changed.connect(on_change, dispatch_uid="test-perm")
    try:
        with with_tenant(hanbit), audit_context(boss, request_id="req-audit"):
            roles.assign_role(boss, kim.pk, "staff")
            roles.clone_role(boss, "staff", "tutor", "튜터")
            roles.update_role(boss, "tutor", scopes=["booking.read"])
            roles.unassign_role(boss, kim.pk, "viewer")
    finally:
        role_changed.disconnect(dispatch_uid="test-perm")
    assert seen == [
        ("assigned", "staff"),
        ("created", "tutor"),
        ("updated", "tutor"),
        ("unassigned", "viewer"),
    ]
    rows = AuditEvent.objects.filter(request_id="req-audit").order_by("at", "id")
    assert [(r.action, r.target_type, r.changes) for r in rows] == [
        ("perm.role.assigned", "membership", {"roles": [["viewer"], ["staff", "viewer"]]}),
        (
            "perm.role.created",
            "role",
            {
                "key": [None, "tutor"],
                "scopes": [
                    None,
                    [
                        "audit.read",
                        "booking.read",
                        "booking.update",
                        "commerce.order",
                        "documents.issue",
                        "documents.read",
                        "payments.pay",
                        "payments.read",
                    ],
                ],
            },
        ),
        (
            "perm.role.updated",
            "role",
            {
                "scopes": [
                    [
                        "audit.read",
                        "booking.read",
                        "booking.update",
                        "commerce.order",
                        "documents.issue",
                        "documents.read",
                        "payments.pay",
                        "payments.read",
                    ],
                    ["booking.read"],
                ]
            },
        ),
        ("perm.role.unassigned", "membership", {"roles": [["staff", "viewer"], ["staff"]]}),
    ]


def test_enable_membership_audits_once_and_is_idempotent(hanbit: Tenant) -> None:
    boss = _user(member(hanbit, "boss", "owner"))
    kim = member(hanbit, "kim", "viewer", status="disabled")
    with with_tenant(hanbit), audit_context(boss, request_id="req-enable"):
        assert roles.enable_membership(boss, kim.pk).status == "active"
        assert roles.enable_membership(boss, kim.pk).status == "active"
    rows = AuditEvent.objects.filter(request_id="req-enable")
    assert [(r.action, r.target_id, r.changes) for r in rows] == [
        ("perm.membership.enabled", str(kim.pk), {"status": ["disabled", "active"]})
    ]


# owner 동시 강등 -------------------------------------------------------------


@pytest.mark.skipif(connection.vendor == "sqlite", reason="행 잠금은 서버 DB 에서만 시험한다")
@pytest.mark.django_db(transaction=True)
def test_two_owners_demoting_each_other_leaves_one(monkeypatch: pytest.MonkeyPatch) -> None:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    a, b = member(hanbit, "a", "owner"), member(hanbit, "b", "owner")
    pa, pb = _user(a), _user(b)

    # 둘 다 앞 검사(④ owner 만)를 지난 뒤에 잠그러 간다 — 잠금이 없으면 둘 다 성공한다.
    both_checked = threading.Barrier(2, timeout=5)
    lock = roles._lock_owner_assignments

    def lock_after_both(tenant: Tenant) -> list[object]:
        both_checked.wait()
        return list(lock(tenant))

    monkeypatch.setattr(roles, "_lock_owner_assignments", lock_after_both)
    outcomes: dict[str, str] = {}

    def demote(name: str, actor: Principal, target: Membership) -> None:
        try:
            with with_tenant(hanbit), audit_context(actor, request_id=f"req-race-{name}"):
                roles.unassign_role(actor, target.pk, "owner")
            outcomes[name] = "ok"
        except roles.RoleProtected as error:
            outcomes[name] = str(error)
        finally:
            connection.close()

    threads = [
        threading.Thread(target=demote, args=("a", pa, b)),
        threading.Thread(target=demote, args=("b", pb, a)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=8)

    assert sorted(outcomes.values()) == ["ok", roles._MESSAGES["last_owner"]]
    owners = Role.objects.get(key="owner", tenant__isnull=True).assignments.count()
    assert owners == 1
    loser = next(k for k, v in outcomes.items() if v != "ok")
    denied = AuditEvent.objects.get(request_id=f"req-race-{loser}", kind="security")
    assert (denied.action, denied.meta["reason"]) == ("member.manage", "last_owner")


def test_compat_vector_role_changed(hanbit: Tenant) -> None:
    """호환 벡터 `core/events/perm.role.changed.json` — 동기 신호 인자 그대로."""
    boss = _user(member(hanbit, "boss", "owner"))
    kim = member(hanbit, "kim", "viewer")
    with (
        event_compat.recording("perm.role.changed") as seen,
        with_tenant(hanbit),
        audit_context(boss, request_id="req-compat"),
    ):
        roles.assign_role(boss, kim.pk, "staff")
    event_compat.check("assigned", seen, "perm.role.changed")
