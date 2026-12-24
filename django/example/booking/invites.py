"""초대 받기의 앱 정책(`SANDCORP_KIT["PERM"]["INVITE_CHECK"]`) — 한 사람은 학원 하나에만 속한다."""

from django.contrib.auth.base_user import AbstractBaseUser

from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.models import Membership
from sandcorp_kit.perm.models import Invite


def one_academy_only(invite: Invite, user: AbstractBaseUser) -> None:
    others = Membership.objects.filter(user_id=user.pk, status=Membership.Status.ACTIVE)
    if others.exclude(tenant_id=invite.tenant_id).exists():
        raise Conflict("이미 다른 학원에 속해 있다", code="other_academy")
