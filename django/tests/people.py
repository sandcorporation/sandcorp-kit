"""시험 도우미 — 테넌트 멤버와 역할(`kit_perm`)."""

from django.contrib.auth.models import User
from django.test import Client

from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Role, RoleAssignment


def member(tenant: Tenant, username: str, *roles: str, status: str = "active") -> Membership:
    """멤버십 하나와 역할 배정. 역할 키는 전역 역할이나 그 테넌트의 역할."""
    user = User.objects.create(username=username)
    membership = Membership.objects.create(tenant=tenant, user=user, status=status)
    for key in roles:
        role = Role.objects.filter(key=key, tenant__in=[tenant]).first() or Role.objects.get(
            key=key, tenant__isnull=True
        )
        RoleAssignment.objects.create(membership=membership, role=role)
    return membership


def login(membership: Membership) -> Client:
    client = Client()
    client.force_login(membership.user)
    return client


def staff(tenant: Tenant, username: str, *roles: str) -> Client:
    return login(member(tenant, username, *roles))
