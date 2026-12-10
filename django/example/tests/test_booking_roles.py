"""데모 시나리오 — 학원 역할. 열람자는 목록만, 강사는 예약 수정,
원장은 역할을 나누되 자기 권한은 못 넓힌다.

역할 선언은 `config/settings.py` 의 `SANDCORP_KIT["PERM"]`, 역할 관리 HTTP 는 `/kit/perm/`.
"""

from dataclasses import dataclass

import pytest
from booking.models import Booking, Course, Student
from django.test import Client

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role
from tests.people import login, member

pytestmark = pytest.mark.django_db

HANBIT = {"X-Tenant": "hanbit"}


@dataclass
class Academy:
    booking: Booking
    owner: Membership
    director: Membership
    teacher: Membership
    viewer: Membership


@pytest.fixture
def academy() -> Academy:
    hanbit = Tenant.objects.create(slug="hanbit", name="한빛 수학학원")
    teacher = member(hanbit, "teacher", "staff")
    with with_tenant(hanbit):
        booking = Booking.objects.create(
            course=Course.objects.create(name="수학 1반", instructor=teacher),
            student=Student.objects.create(name="가상 학생 김", phone="010-0000-1234"),
        )
    return Academy(
        booking,
        owner=member(hanbit, "owner", "owner"),
        director=member(hanbit, "director", "admin"),
        teacher=teacher,
        viewer=member(hanbit, "viewer", "viewer"),
    )


def _send(client: Client, method: str, url: str, rid: str, body: object = None) -> object:
    call = getattr(client, method)
    headers = {**HANBIT, "X-Request-ID": rid}
    if body is None:
        return call(url, headers=headers)
    return call(url, body, content_type="application/json", headers=headers)


def _denied(response: object, rid: str) -> tuple[int, str, str, str]:
    """(상태, 오류 코드, 보안 기록 action, reason)."""
    event = AuditEvent.objects.get(request_id=rid, kind="security")
    body = response.json()  # type: ignore[attr-defined]
    return response.status_code, body["error"], event.action, event.meta["reason"]  # type: ignore[attr-defined]


def test_viewer_reads_list_only(academy: Academy) -> None:
    viewer = login(academy.viewer)
    url = f"/api/bookings/{academy.booking.pk}"

    assert _send(viewer, "get", "/api/bookings", "v-list").status_code == 200  # type: ignore[attr-defined]
    response = _send(viewer, "patch", url, "v-edit", {"memo": "창가 자리"})
    assert _denied(response, "v-edit") == (403, "insufficient_scope", "booking.update", "scope")
    response = _send(viewer, "get", f"/kit/audit/booking/{academy.booking.pk}/", "v-audit")
    assert _denied(response, "v-audit") == (403, "insufficient_scope", "audit.read", "scope")
    response = _send(viewer, "get", "/kit/perm/roles/", "v-roles")
    assert _denied(response, "v-roles") == (403, "insufficient_scope", "role.read", "scope")


def test_teacher_edits_but_cannot_confirm(academy: Academy) -> None:
    teacher = login(academy.teacher)
    url = f"/api/bookings/{academy.booking.pk}"

    assert _send(teacher, "patch", url, "t-edit", {"memo": "창가 자리"}).status_code == 200  # type: ignore[attr-defined]
    # 거부 기록이 롤백 뒤에도 남는 것은 test_booking_audit(서버 DB)가 본다.
    response = _send(teacher, "patch", url, "t-confirm", {"status": "confirmed"})
    assert response.status_code == 403  # type: ignore[attr-defined]
    assert response.json()["error"] == "insufficient_scope"  # type: ignore[attr-defined]
    # 학생 연락처(`student.read_contact`)는 원장만 본다.
    assert "student__phone" not in teacher.get(url, headers=HANBIT).json()
    assert "student__phone" in login(academy.director).get(url, headers=HANBIT).json()


def test_removed_role_shrinks_scopes_on_next_request(academy: Academy) -> None:
    director, teacher = login(academy.director), login(academy.teacher)
    url = f"/api/bookings/{academy.booking.pk}"
    roles_url = f"/kit/perm/members/{academy.teacher.pk}/roles"

    response = _send(director, "put", f"{roles_url}/viewer/", "d-add")
    assert response.json() == {"membership": academy.teacher.pk, "roles": ["staff", "viewer"]}  # type: ignore[attr-defined]
    assert _send(director, "delete", f"{roles_url}/staff/", "d-del").json()["roles"] == ["viewer"]  # type: ignore[attr-defined]

    response = _send(teacher, "patch", url, "t-after", {"memo": "늦음"})
    assert response.status_code == 403  # type: ignore[attr-defined]


def test_director_cannot_widen_own_power(academy: Academy) -> None:
    director = login(academy.director)
    me = f"/kit/perm/members/{academy.director.pk}/roles"

    # ③ 기본 역할은 고칠 수 없다.
    response = _send(director, "patch", "/kit/perm/roles/admin/", "d-global", {"scopes": ["*"]})
    assert _denied(response, "d-global") == (403, "role_protected", "role.manage", "global_role")
    # ② 자기에게 owner·새 역할을 줄 수 없다.
    response = _send(director, "put", f"{me}/owner/", "d-self-owner")
    assert _denied(response, "d-self-owner") == (
        403,
        "role_protected",
        "member.manage",
        "self_role",
    )
    clone = {"from": "admin", "key": "vice", "name": "부원장"}
    assert _send(director, "post", "/kit/perm/roles/", "d-clone", clone).status_code == 201  # type: ignore[attr-defined]
    response = _send(director, "put", f"{me}/vice/", "d-self-vice")
    assert _denied(response, "d-self-vice") == (403, "role_protected", "member.manage", "self_role")
    # ① 자기에게 없는 스코프는 다른 역할에도 넣을 수 없다.
    response = _send(director, "patch", "/kit/perm/roles/vice/", "d-wide", {"scopes": ["*"]})
    assert _denied(response, "d-wide") == (
        403,
        "role_protected",
        "role.manage",
        "delegation_ceiling",
    )
    # ④ owner 는 owner 만 준다.
    response = _send(
        director, "put", f"/kit/perm/members/{academy.teacher.pk}/roles/owner/", "d-own"
    )
    assert _denied(response, "d-own") == (403, "role_protected", "member.manage", "owner_only")

    # 원장이 가진 역할을 owner 가 넓혀 주는 것은 된다 — 그 뒤 원장은 그 역할을 고치지 못한다.
    owner = login(academy.owner)
    assert _send(owner, "put", f"{me}/vice/", "o-give").status_code == 200  # type: ignore[attr-defined]
    response = _send(director, "patch", "/kit/perm/roles/vice/", "d-own-role", {"scopes": []})
    assert _denied(response, "d-own-role") == (403, "role_protected", "role.manage", "self_role")

    admin = Role.objects.get(key="admin", tenant__isnull=True)
    assert "*" not in admin.scopes
    roles = {r["key"]: r for r in director.get("/kit/perm/roles/", headers=HANBIT).json()["items"]}
    assert roles["vice"]["scopes"] == sorted(admin.scopes)
    assert (roles["vice"]["global"], roles["admin"]["system"]) == (False, True)


def test_owner_cannot_drop_self_nor_be_disabled_by_director(academy: Academy) -> None:
    owner, director = login(academy.owner), login(academy.director)
    mine = f"/kit/perm/members/{academy.owner.pk}"

    response = _send(owner, "delete", f"{mine}/roles/owner/", "o-self")
    assert _denied(response, "o-self") == (403, "role_protected", "member.manage", "self_role")
    response = _send(director, "post", f"{mine}/disable/", "d-disable")
    assert _denied(response, "d-disable") == (403, "role_protected", "member.manage", "owner_only")

    response = _send(owner, "post", f"/kit/perm/members/{academy.director.pk}/disable/", "o-dis")
    assert response.json() == {"membership": academy.director.pk, "status": "disabled"}  # type: ignore[attr-defined]
    assert director.get("/api/bookings", headers=HANBIT).status_code == 403


def test_disabled_director_is_restored_by_owner_only(academy: Academy) -> None:
    owner, teacher, director = login(academy.owner), login(academy.teacher), login(academy.director)
    byeol = Tenant.objects.create(slug="byeol", name="별빛 학원")
    outsider = login(member(byeol, "byeol-owner", "owner"))
    url = f"/kit/perm/members/{academy.director.pk}/enable/"
    assert _send(owner, "post", f"/kit/perm/members/{academy.director.pk}/disable/", "o-dis")
    assert director.get("/api/bookings", headers=HANBIT).status_code == 403

    response = _send(teacher, "post", url, "t-enable")
    assert _denied(response, "t-enable") == (403, "insufficient_scope", "member.manage", "scope")
    response = outsider.post(url, headers={"X-Tenant": "byeol", "X-Request-ID": "b-enable"})
    assert response.status_code == 404
    assert director.get("/api/bookings", headers=HANBIT).status_code == 403

    response = _send(owner, "post", url, "o-enable")
    assert response.json() == {"membership": academy.director.pk, "status": "active"}  # type: ignore[attr-defined]
    assert director.get("/api/bookings", headers=HANBIT).status_code == 200
    rows = AuditEvent.objects.filter(action="perm.membership.enabled")
    assert [(r.target_id, r.changes) for r in rows] == [
        (str(academy.director.pk), {"status": ["disabled", "active"]})
    ]
