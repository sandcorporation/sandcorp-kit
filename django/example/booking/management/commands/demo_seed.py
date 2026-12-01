"""데모 자료 — 가상 학원 「한빛수학학원」과 직원 계정(`docs/design.md` §7).

    python manage.py demo_seed [--password <비밀번호>]

다시 돌려도 같은 상태가 된다(있으면 건너뛴다). 비밀번호 기본값은 `DEMO_PASSWORD` 환경 변수,
없으면 데모 전용 값이다 — 운영에서 쓰지 않는다.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from booking.models import Booking, Course, Student
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment

TENANT_SLUG = "hanbit"
TENANT_NAME = "한빛수학학원"
# 사용자 이름 → 전역 역할 키.
STAFF = {"owner": "owner", "director": "admin", "teacher": "staff", "viewer": "viewer"}
# 수업 이름 → 담당 강사(사용자 이름). 비면 원장만 고친다.
COURSES = {"수학 1반": "teacher", "수학 2반": None, "심화 수학": None}
# (학생, 연락처, 수업, 상태, 시작 KST) — 가상 이름·010-0000-xxxx(§7).
BOOKINGS = [
    ("가상 학생 김", "010-0000-0101", "수학 1반", "requested", "2026-11-03T16:00"),
    ("가상 학생 이", "010-0000-0102", "수학 1반", "confirmed", "2026-11-03T16:00"),
    ("가상 학생 박", "010-0000-0103", "수학 1반", "requested", "2026-11-05T16:00"),
    ("가상 학생 최", "010-0000-0104", "수학 2반", "confirmed", "2026-11-04T18:00"),
    ("가상 학생 정", "010-0000-0105", "수학 2반", "cancelled", "2026-11-04T18:00"),
    ("가상 학생 강", "010-0000-0106", "심화 수학", "requested", "2026-11-06T19:30"),
    ("가상 학생 조", "010-0000-0107", "심화 수학", "expired", "2026-11-01T19:30"),
]


class Command(BaseCommand):
    help = "데모 학원과 직원 계정을 만든다"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--password", default=os.environ.get("DEMO_PASSWORD", "demo-pass-1234"))

    def handle(self, *args: Any, **options: Any) -> None:
        password: str = options["password"]
        with transaction.atomic():
            tenant, _ = Tenant.objects.get_or_create(
                slug=TENANT_SLUG, defaults={"name": TENANT_NAME}
            )
            for username, role_key in STAFF.items():
                user, created = User.objects.get_or_create(username=username)
                if created:
                    user.set_password(password)
                    user.save(update_fields=["password"])
                membership, _ = Membership.objects.update_or_create(
                    tenant=tenant, user=user, defaults={"status": "active"}
                )
                role = Role.objects.get(key=role_key, tenant__isnull=True)
                RoleAssignment.objects.get_or_create(membership=membership, role=role)
            with with_tenant(tenant):
                if not Course.objects.exists():
                    _seed_bookings(tenant)
        self.stdout.write(f"demo_seed: {TENANT_SLUG} 직원 {len(STAFF)}명, 예약 {len(BOOKINGS)}건")


def _seed_bookings(tenant: Tenant) -> None:
    kst = timezone(timedelta(hours=9))
    courses = {}
    for name, instructor in COURSES.items():
        teacher = (
            Membership.objects.get(tenant=tenant, user__username=instructor) if instructor else None
        )
        courses[name] = Course.objects.create(name=name, instructor=teacher)
    for student_name, phone, course, status, starts in BOOKINGS:
        student = Student.objects.create(name=student_name, phone=phone, course=courses[course])
        Booking.objects.create(
            course=courses[course],
            student=student,
            status=status,
            starts_at=datetime.fromisoformat(starts).replace(tzinfo=kst),
            created_at=datetime(2026, 11, 1, 9, 0, tzinfo=kst),
        )
