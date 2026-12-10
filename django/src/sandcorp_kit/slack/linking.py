"""사람 잇기(spec/modules/slack.md 「사람 잇기」) — Slack 사용자 → 그 테넌트의 활성 멤버 한 명.

모두 맞을 때만 잇는다: 본문 `user.team_id` = 설치 team / `users.info`(봇 토큰)로 게스트·탈퇴·봇
아님 / 그 메일(대소문자 무시)이 그 테넌트 활성 `Membership` 의 활성 사용자 **딱 한 명**과
같다. 메일은 저장·기록하지 않는다. 이어지면 `Principal(kind="user", via="api")` 에
멤버십 실효 스코프를 채운다.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.contrib.auth import get_user_model

from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.slack.client import SlackClient
from sandcorp_kit.slack.models import SlackInstallation

ISSUER = "kit:slack"

WRONG_TEAM = "wrong_team"
GUEST = "guest"
NO_MEMBER = "no_member"
AMBIGUOUS = "ambiguous"


class LinkDenied(Exception):
    """사람을 잇지 못했다 — `reason` 은 `slack.link_denied` 보안 기록의 `meta.reason`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Linked:
    membership: Membership
    principal: Principal


def link(installation: SlackInstallation, user_id: str, user_team_id: str) -> Linked:
    if user_team_id != installation.team_id:
        raise LinkDenied(WRONG_TEAM)
    user = SlackClient(installation).users_info(user_id)
    if user.is_restricted or user.is_ultra_restricted or user.deleted or user.is_bot:
        raise LinkDenied(GUEST)
    if not user.email:
        raise LinkDenied(NO_MEMBER)
    model = get_user_model()
    email_field = model.get_email_field_name()
    found = list(
        Membership.objects.select_related("user").filter(
            tenant_id=installation.tenant_id,
            status=Membership.Status.ACTIVE,
            user__is_active=True,
            **{f"user__{email_field}__iexact": user.email},
        )[:2]
    )
    if not found:
        raise LinkDenied(NO_MEMBER)
    if len(found) > 1:
        raise LinkDenied(AMBIGUOUS)
    membership = found[0]
    principal = Principal(
        iss=ISSUER,
        sub=str(membership.user_id),
        kind="user",
        via="api",
        user_id=str(membership.user_id),
        tenant_id=installation.tenant_id,
        membership_id=membership.pk,
        scopes=membership_scopes(membership.pk),
        display=membership.user.get_username(),
    )
    return Linked(membership, principal)
