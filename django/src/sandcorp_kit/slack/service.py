"""설치 줄 서비스(spec/modules/slack.md 「설치」·「데이터 모델」)."""

from __future__ import annotations

import logging
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Q

from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Conflict, KitError, NotFound, NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.slack.models import SlackInstallation
from sandcorp_kit.slack.states import INSTALLATIONS

ops_log = logging.getLogger("sandcorp_kit.ops")


def find_connected(team_id: str) -> SlackInstallation | None:
    """team 의 연결된 설치 줄. 서명된 본문의 `team.id` 로 테넌트를 정하는 유일한 길이다."""
    return (
        SlackInstallation.objects.select_related("tenant")
        .filter(live_team_id=team_id, status=SlackInstallation.Status.CONNECTED)
        .first()
    )


def find_live(team_id: str) -> SlackInstallation | None:
    """team 의 해제 전 설치 줄 — `connected` 와 `needs_reconnect`. Events 가 쓴다(이미 무효인 줄에
    같은 사건이 다시 와도 줄을 찾아 조건부 전이가 0행으로 끝나게)."""
    return SlackInstallation.objects.select_related("tenant").filter(live_team_id=team_id).first()


def find_disconnected(team_id: str) -> SlackInstallation | None:
    """team 의 가장 나중에 해제한 설치 줄 — 끊긴 team 의 단추에 답할 테넌트를 찾는다."""
    return (
        SlackInstallation.objects.select_related("tenant")
        .filter(team_id=team_id, status=SlackInstallation.Status.DISCONNECTED)
        .order_by("-disconnected_at")
        .first()
    )


SCOPE_MANAGE = "slack.manage"
SCOPE_READ = "slack.read"
AUDIT_DISCONNECTED = "slack.disconnected"
AUDIT_TOKEN_REVOKED = "slack.token_revoked"
AUDIT_INVALIDATED = "slack.invalidated"
AUDIT_RECONNECTED = "slack.reconnected"
# `reconnect_reason` — 토큰이 무효가 된 까닭
REASON_INVALID_AUTH = "invalid_auth"
REASON_APP_UNINSTALLED = "app_uninstalled"
REASON_TOKENS_REVOKED = "tokens_revoked"


def connected_installation() -> SlackInstallation:
    """문맥 테넌트의 연결된 설치 하나(`post_card`·`redraw`·`refresh_channels`). 없으면 404."""
    row = SlackInstallation.objects.filter(
        live_tenant_id=current_tenant().pk, status=SlackInstallation.Status.CONNECTED
    ).first()
    if row is None:
        raise NotFound("연결된 Slack 설치가 없다", code="slack_not_connected")
    return row


def require_connected(installation: SlackInstallation) -> None:
    """Outbox 처리 때 설치가 아직 연결돼 있나 — 끊겼으면 Slack 을 부르지 않고 `NotFound`(dead)."""
    current = SlackInstallation.objects.filter(pk=installation.pk).values_list("status", flat=True)
    if current.first() != SlackInstallation.Status.CONNECTED:
        raise NotFound("Slack 연결이 끊겼다", code="slack_not_connected")


def same_tenant(principal: Principal) -> None:
    """다른 테넌트에서 받은 주체는 이 테넌트의 설치를 건드리지 못한다."""
    if principal.tenant_id not in (None, current_tenant().pk):
        raise NotPermitted("다른 테넌트의 설치다", code="slack_tenant")


def store_installation(
    tenant: Tenant,
    *,
    team_id: str,
    bot_token: str,
    bot_user_id: str = "",
    installed_by: str = "",
    team_name: str = "",
) -> SlackInstallation:
    """설치 줄을 쓴다. 이 테넌트에 같은 team 의 연결된 줄이 이미 있으면 토큰만 바꾼다(재설치).

    다른 테넌트가 그 team 을 연결 중이면 `team_taken`, 이 테넌트에 다른 team 이 연결돼 있으면
    `already_connected`(테넌트당 살아 있는 설치 하나) — 둘 다 `Conflict`. `team_name`(워크스페이스
    이름)은 다시 설치할 때마다 갱신한다(빈 글이면 옛 이름을 둔다). 같은 team 이
    `needs_reconnect` 이면 같은 줄을 `reconnect` 한다(카드·채널 설정이 이어진다). 해제한 줄은
    되살리지 않는다.
    """
    with transaction.atomic():
        same_team = _lock_live(team_id)
        if same_team is not None:
            return _replace(same_team, tenant, bot_token, bot_user_id, installed_by, team_name)
        row = SlackInstallation(
            tenant=tenant,
            team_id=team_id,
            team_name=team_name,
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
            winner = _lock_live(team_id)
            if winner is not None:
                # 같은 team 콜백 둘이 겹쳤다 — 이긴 줄을 읽어 같은 테넌트면 재설치(토큰 교체) 길로,
                # 다른 테넌트면 `team_taken`.
                return _replace(winner, tenant, bot_token, bot_user_id, installed_by, team_name)
            raise Conflict(
                "이 테넌트에는 이미 다른 team 이 연결돼 있다", code="already_connected"
            ) from error
        return row


def _lock_live(team_id: str) -> SlackInstallation | None:
    """그 team 의 살아 있는 설치 줄(없으면 None)을 잠그고 읽는다."""
    return SlackInstallation.objects.select_for_update().filter(live_team_id=team_id).first()


def _replace(
    same_team: SlackInstallation,
    tenant: Tenant,
    bot_token: str,
    bot_user_id: str,
    installed_by: str,
    team_name: str,
) -> SlackInstallation:
    """살아 있는 같은 team 줄에 새 토큰을 건다 — 같은 테넌트만(아니면 `team_taken`)."""
    if same_team.tenant_id != tenant.pk:
        raise Conflict("그 team 은 다른 테넌트에 연결돼 있다", code="team_taken")
    if same_team.status == SlackInstallation.Status.NEEDS_RECONNECT:
        return _reconnect(same_team, bot_token, bot_user_id, installed_by, team_name)
    same_team.bot_token = bot_token
    same_team.bot_user_id = bot_user_id
    same_team.installed_by = installed_by
    same_team.installed_at = now()
    same_team.team_name = team_name or same_team.team_name  # 이름을 안 주면 있던 이름을 둔다
    same_team.save(
        update_fields=["bot_token", "bot_user_id", "installed_by", "installed_at", "team_name"]
    )
    return same_team


def _reconnect(
    row: SlackInstallation, bot_token: str, bot_user_id: str, installed_by: str, team_name: str
) -> SlackInstallation:
    """`needs_reconnect → connected` — 새 토큰을 받고 무효 표시를 비운다. 잠금 안에서 부른다."""
    fresh: dict[str, Any] = {
        "bot_token": bot_token,
        "bot_user_id": bot_user_id,
        "installed_by": installed_by,
        "installed_at": now(),
        "reconnect_reason": "",
        "reconnect_needed_at": None,
    }
    if team_name:
        fresh["team_name"] = team_name
    INSTALLATIONS.transition_or_raise(SlackInstallation.objects, row.pk, "reconnect", **fresh)
    INSTALLATIONS.mirror(row, "reconnect", **fresh)
    record_change(
        AUDIT_RECONNECTED,
        target_type="slack_installation",
        target_id=row.pk,
        changes={},
        meta={"team_id": row.team_id},
        tenant_id=row.tenant_id,
    )
    return row


def mark_invalid(installation: SlackInstallation, reason: str) -> bool:
    """`connected → needs_reconnect`(`mark_invalid`) — 조건부 전이라 한 번만 이긴다.

    `installation.installed_at`(그 호출이 본 판)이 줄의 현재 판과 같을 때만 전이한다.
    이긴 쪽만 감사 `slack.invalidated` 를 쓰고 참을 준다. 이미 무효이거나 끊긴 줄·같은 사건의
    재전송은 0행이라 거짓이다. 토큰은 그대로 둔다(끊는 것은 `disconnect`) — 보내기만 멈춘다. 호출자
    트랜잭션이 롤백되면 같이 사라지니, 요청 트랜잭션 밖에서(`non_atomic`) 부른다.
    """
    gone: dict[str, Any] = {"reconnect_reason": reason, "reconnect_needed_at": now()}
    with transaction.atomic():
        changed = INSTALLATIONS.transition(
            SlackInstallation.objects,
            installation.pk,
            "mark_invalid",
            # 그 호출이 쓴 토큰의 판이 아직 현재 판일 때만 — 재연결 직후 늦게 끝난 옛 토큰 호출이
            # 새 연결을 되돌리지 못한다.
            guard=Q(installed_at=installation.installed_at),
            **gone,
        )
        if not changed:
            return False
        record_change(
            AUDIT_INVALIDATED,
            target_type="slack_installation",
            target_id=installation.pk,
            changes={},
            meta={"team_id": installation.team_id, "reason": reason},
            tenant_id=installation.tenant_id,
        )
    INSTALLATIONS.mirror(installation, "mark_invalid", **gone)
    return True


def disconnect(principal: Principal) -> SlackInstallation:
    """이 테넌트의 설치를 끊는다(`connected`·`needs_reconnect` → `disconnected`, `slack.manage`).

    토큰을 지우고 `live_*` 를 비워 같은 team·테넌트가 새 줄로 다시 연결할 수 있게 한다. 줄과 카드는
    남는다(옛 카드용). 연결된 설치가 없으면(이미 끊었거나 처음부터 없음) `NotFound`.

    Slack 쪽 토큰 폐기(`auth.revoke`)는 **끊기가 커밋된 뒤** 한다(`transaction.on_commit`) — 입구가
    HTTP 든 admin 이든 앱 직접 호출이든(`ATOMIC_REQUESTS`·앱의 `atomic` 안이어도) 바깥 롤백이
    토큰만 죽이고 줄은 `connected` 로 남기지 않는다. 폐기할 토큰은 줄을 잠근 채 읽은 것이라(재설치가
    토큰을 바꾸는 사이와 겹쳐도) 지금 끊는 그 토큰이다. 폐기가 실패해도(오류·일시 오류·이미 무효)
    끊기는 이미 끝났고, 결과는 감사 `slack.token_revoked`(`meta.revoke` 는 `ok`·`failed`, 실패
    갈래는 `meta.revoke_error`)에 남는다. `slack.disconnected` 의 `meta.revoke` 는 `scheduled`(커밋
    뒤 부른다)·`skipped`(`needs_reconnect` 줄 — 토큰이 이미 무효라 부르지 않는다)다.
    """
    if principal.kind != "system":  # 관리 명령(`cli`)의 시스템 주체는 스코프를 보지 않는다
        require(principal, SCOPE_MANAGE)
    tenant = current_tenant()
    same_tenant(principal)
    with transaction.atomic():
        row = (
            SlackInstallation.objects.select_for_update()
            .filter(
                live_tenant_id=tenant.pk,
                status__in=[
                    SlackInstallation.Status.CONNECTED,
                    SlackInstallation.Status.NEEDS_RECONNECT,
                ],
            )
            .first()
        )
        if row is None:
            raise NotFound("연결된 Slack 설치가 없다", code="slack_not_connected")
        # 잠근 줄의 토큰 — 끊고 나면 줄에는 없다
        token = row.secret if row.status == SlackInstallation.Status.CONNECTED else ""
        gone: dict[str, Any] = {
            "disconnected_at": now(),
            "bot_token": "",
            "live_team_id": None,
            "live_tenant_id": None,
        }
        changed = INSTALLATIONS.transition(SlackInstallation.objects, row.pk, "disconnect", **gone)
        if not changed:  # 경합에 진 쪽
            raise NotFound("연결된 Slack 설치가 없다", code="slack_not_connected")
        record_change(
            AUDIT_DISCONNECTED,
            target_type="slack_installation",
            target_id=row.pk,
            changes={},
            meta={"team_id": row.team_id, "revoke": "scheduled" if token else "skipped"},
            tenant_id=tenant.pk,
        )
        if token:
            _revoke_after_commit(token, row.pk, row.team_id, tenant.pk, principal)
    INSTALLATIONS.mirror(row, "disconnect", **gone)
    return row


def _revoke_after_commit(
    token: str, installation_id: str, team_id: str, tenant_id: str, principal: Principal
) -> None:
    """바깥 트랜잭션까지 커밋된 뒤 토큰을 폐기하고 결과를 감사에 남긴다(실패해도 끊기는 그대로)."""
    inherit = current_audit_context()

    def run() -> None:
        from sandcorp_kit.slack import client  # client 가 이 모듈을 쓴다(순환)

        meta: dict[str, object] = {"team_id": team_id, "revoke": "ok"}
        try:
            client.auth_revoke(token)
        except Exception as error:  # 어댑터 버그(`AttributeError` 등)도 감사를 건너뛰게 하지 않는다
            code = error.code if isinstance(error, KitError) else type(error).__name__
            ops_log.warning("Slack 토큰 폐기에 실패했다 — 끊기는 끝났다 reason=%s", code)
            meta.update(revoke="failed", revoke_error=code)
        with audit_context(principal, inherit=inherit):
            record_change(
                AUDIT_TOKEN_REVOKED,
                target_type="slack_installation",
                target_id=installation_id,
                changes={},
                meta=meta,
                tenant_id=tenant_id,
            )

    transaction.on_commit(run, robust=True)
