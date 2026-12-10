"""설치 줄 서비스(spec/modules/slack.md 「설치」·「데이터 모델」)."""

from __future__ import annotations

from django.db import IntegrityError, transaction

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.slack.models import SlackInstallation
from sandcorp_kit.slack.states import INSTALLATIONS


def find_connected(team_id: str) -> SlackInstallation | None:
    """team 의 연결된 설치 줄. 서명된 본문의 `team.id` 로 테넌트를 정하는 유일한 길이다."""
    return (
        SlackInstallation.objects.select_related("tenant")
        .filter(live_team_id=team_id, status=SlackInstallation.Status.CONNECTED)
        .first()
    )


def store_installation(
    tenant: Tenant,
    *,
    team_id: str,
    bot_token: str,
    bot_user_id: str = "",
    installed_by: str = "",
) -> SlackInstallation:
    """설치 줄을 쓴다. 이 테넌트에 같은 team 의 연결된 줄이 이미 있으면 토큰만 바꾼다(재설치).

    다른 테넌트가 그 team 을 연결 중이면 `team_taken`, 이 테넌트에 다른 team 이 연결돼 있으면
    `already_connected`(테넌트당 살아 있는 설치 하나) — 둘 다 `Conflict`. 해제한 줄은 이 모듈이 아직
    만들지 않는다.
    """
    with transaction.atomic():
        same_team = (
            SlackInstallation.objects.select_for_update().filter(live_team_id=team_id).first()
        )
        if same_team is not None:
            if same_team.tenant_id != tenant.pk:
                raise Conflict("그 team 은 다른 테넌트에 연결돼 있다", code="team_taken")
            same_team.bot_token = bot_token
            same_team.bot_user_id = bot_user_id
            same_team.installed_by = installed_by
            same_team.installed_at = now()
            same_team.save(
                update_fields=["bot_token", "bot_user_id", "installed_by", "installed_at"]
            )
            return same_team
        row = SlackInstallation(
            tenant=tenant,
            team_id=team_id,
            bot_token=bot_token,
            bot_user_id=bot_user_id,
            installed_by=installed_by,
            installed_at=now(),
            live_team_id=team_id,
            live_tenant_id=tenant.pk,
        )
        INSTALLATIONS.check_initial(SlackInstallation.Status.CONNECTED, row)
        try:
            with transaction.atomic():
                row.save(force_insert=True)
        except IntegrityError as error:  # 같은 테넌트의 다른 team, 또는 경합에 진 같은 team
            if SlackInstallation.objects.filter(live_team_id=team_id).exists():
                raise Conflict("그 team 은 이미 연결돼 있다", code="team_taken") from error
            raise Conflict(
                "이 테넌트에는 이미 다른 team 이 연결돼 있다", code="already_connected"
            ) from error
        return row
