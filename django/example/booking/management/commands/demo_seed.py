"""데모 자료 — 가상 학원 「한빛수학학원」과 직원 계정(`docs/design.md` §7).

    python manage.py demo_seed [--password <비밀번호>]

다시 돌려도 같은 상태가 된다(있으면 건너뛴다). 비밀번호 기본값은 `DEMO_PASSWORD` 환경 변수,
없으면 데모 전용 값이다 — 운영에서 쓰지 않는다.
"""

from __future__ import annotations

import os
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment

TENANT_SLUG = "hanbit"
TENANT_NAME = "한빛수학학원"
# 사용자 이름 → 전역 역할 키.
STAFF = {"owner": "owner", "director": "admin", "teacher": "staff", "viewer": "viewer"}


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
        self.stdout.write(f"demo_seed: {TENANT_SLUG} 직원 {len(STAFF)}명")
