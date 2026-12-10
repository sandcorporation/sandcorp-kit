"""설치(OAuth v2) 흐름(spec/modules/slack.md 「설치」).

`start` 가 1회용 state 줄을 쓰고 승인 주소를 준다. `finish`(콜백)는 **state 줄에서만** 테넌트를
정한다 — 호스트·`X-Tenant`·세션이 말하는 테넌트는 보지 않는다. 순서: ① 취소 ② state(서명·존재·기한·
시작한 사람·스코프·1회) ③ 승인 코드 교환 ④⑤ 설치 줄 쓰기. 실패는 `InstallRefused(reason)` 하나로
올라 HTTP 가 `RETURN_URL?slack=error&reason=<reason>` 으로 보낸다. 비밀(서명 키·코드·봇 토큰)은
기록·오류에 싣지 않는다.
"""

from __future__ import annotations

import hmac
from datetime import timedelta

from django.db.models import Q
from django.utils.crypto import salted_hmac

from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import Conflict, KitError, NotPermitted
from sandcorp_kit.core.ids import token_urlsafe
from sandcorp_kit.core.models import Membership
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.slack import client, conf, service
from sandcorp_kit.slack.models import SlackInstallation, SlackInstallState

SCOPE_MANAGE = "slack.manage"
AUDIT_INSTALLED = "slack.installed"
ACTION_STATE = "slack.install_state"
ACTION_INSTALL = "slack.install"

CANCELLED = "cancelled"
STATE_MISMATCH = "state_mismatch"
TEAM_TAKEN = "team_taken"
SLACK_ERROR = "slack_error"
ALREADY_CONNECTED = "already_connected"

_SALT = "sandcorp_kit.slack.install_state"


class InstallRefused(Exception):
    """설치를 끝내지 못했다 — `reason` 이 콜백이 돌려보내는 `reason` 쿼리 값이다."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _sign(nonce: str, tenant_id: str, user_id: str) -> str:
    """nonce·테넌트·시작한 사람에 묶인 서명 — state 한 벌이 다른 사람·테넌트에 못 쓰이게."""
    return salted_hmac(_SALT, f"{nonce}:{tenant_id}:{user_id}", algorithm="sha256").hexdigest()


def start(principal: Principal) -> str:
    """state 줄을 쓰고 Slack 승인 주소를 준다. 스코프 `slack.manage`, 사람 사용자만."""
    require(principal, SCOPE_MANAGE)
    if principal.kind != "user" or not principal.user_id or principal.tenant_id is None:
        raise NotPermitted("설치는 테넌트의 사용자가 시작한다", code="slack_user_required")
    nonce = token_urlsafe(24)
    SlackInstallState.objects.create(
        nonce=nonce,
        tenant_id=principal.tenant_id,
        started_by=principal.user_id,
        expires_at=now() + timedelta(seconds=conf.STATE_LIFETIME_SECONDS),
    )
    state = f"{nonce}.{_sign(nonce, principal.tenant_id, principal.user_id)}"
    return client.authorize_url(state, conf.redirect_uri(), conf.scopes())


def _refuse_state(reason: str, tenant_id: str | None = None) -> InstallRefused:
    record_security(ACTION_STATE, reason, tenant_id=tenant_id)
    return InstallRefused(STATE_MISMATCH)


def _starter(row: SlackInstallState, who: Principal | None) -> Principal:
    """세션 주체가 이 state 를 시작한 사람이고 지금도 그 테넌트의 `slack.manage` 를 가졌나.

    테넌트는 state 줄의 것이다 — 요청의 주체가 어느 테넌트를 말하든 보지 않고 멤버십을 다시 찾는다.
    """
    if who is None or who.kind != "user" or who.via != "web" or who.user_id != row.started_by:
        raise _refuse_state("wrong_user", row.tenant_id)
    membership = (
        Membership.objects.filter(
            tenant_id=row.tenant_id,
            user_id=row.started_by,
            status=Membership.Status.ACTIVE,
            user__is_active=True,
        )
        .select_related("user")
        .first()
    )
    if membership is None:
        raise _refuse_state("not_a_member", row.tenant_id)
    held = membership_scopes(membership.pk)
    if not has_scope(held, SCOPE_MANAGE):
        raise _refuse_state("scope_lost", row.tenant_id)
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(membership.user_id),
        kind="user",
        via="web",
        user_id=str(membership.user_id),
        tenant_id=row.tenant_id,
        membership_id=membership.pk,
        scopes=held,
        display=membership.user.get_username(),
    )


def _consume(state: str, who: Principal | None) -> tuple[SlackInstallState, Principal]:
    nonce, _, signature = state.partition(".")
    row = (
        SlackInstallState.objects.select_related("tenant").filter(nonce=nonce).first()
        if nonce
        else None
    )
    if row is None or not signature:
        raise _refuse_state("unknown")
    expected = _sign(row.nonce, row.tenant_id, row.started_by)
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise _refuse_state("bad_signature", row.tenant_id)
    if row.used_at is not None:
        raise _refuse_state("used", row.tenant_id)
    if row.expires_at <= now():
        raise _refuse_state("expired", row.tenant_id)
    principal = _starter(row, who)
    # 한 번만: 조건부 UPDATE 가 이긴 쪽만 계속한다(동시에 온 두 번째·재전송은 0행).
    won = SlackInstallState.objects.filter(
        Q(used_at__isnull=True), pk=row.pk, expires_at__gt=now()
    ).update(used_at=now())
    if not won:
        raise _refuse_state("used", row.tenant_id)
    return row, principal


def finish(*, state: str, code: str, error: str, who: Principal | None) -> SlackInstallation:
    """콜백 한 번. 설치 줄을 쓰고 돌려주거나 `InstallRefused` 를 올린다."""
    if error == "access_denied":
        raise InstallRefused(CANCELLED)
    row, principal = _consume(state, who)
    with with_tenant(row.tenant), audit_context(principal, inherit=current_audit_context()):
        if error or not code:
            raise InstallRefused(SLACK_ERROR)
        try:
            grant = client.oauth_access(code, conf.redirect_uri())
        except (
            KitError
        ) as failure:  # Slack ok:false·일시 오류 — 이유는 줄 수 없고(비밀 가능) 갈래만
            record_security(
                ACTION_INSTALL, SLACK_ERROR, tenant_id=row.tenant_id, meta={"code": failure.code}
            )
            raise InstallRefused(SLACK_ERROR) from None
        try:
            installation = service.store_installation(
                row.tenant,
                team_id=grant.team_id,
                bot_token=grant.bot_token,
                bot_user_id=grant.bot_user_id,
                installed_by=grant.installed_by,
                team_name=grant.team_name,
            )
        except Conflict as conflict:
            reason = TEAM_TAKEN if conflict.code == "team_taken" else ALREADY_CONNECTED
            record_security(ACTION_INSTALL, reason, tenant_id=row.tenant_id)
            raise InstallRefused(reason) from None
        record_change(
            AUDIT_INSTALLED,
            target_type="slack_installation",
            target_id=installation.pk,
            changes={},
            meta={"team_id": installation.team_id},
            tenant_id=row.tenant_id,
        )
        return installation
