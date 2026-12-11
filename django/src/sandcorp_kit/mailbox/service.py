"""메일함 연결 서비스(spec/modules/mailbox.md 「OAuth」「토큰 갱신」「공급자 API 감쌈」).

- `start_connect` — state 를 만들고 공급자 authorize 주소를 돌려준다.
- `finish_callback` — 콜백 한 번: state 결속 → 교환 → 계정 식별 → 줄 쓰기. 보낼 주소를 돌려준다.
- `start_reconnect`·`start_extend`·`disconnect` — 같은 계정으로 다시 연결·범위 늘리기(콜백 ⑤ 의
  reconnect·extend 길)·끊기.
- `ensure_access`·`send_mime` — 접근 토큰을 갖추고(줄 잠금 안 다시 읽기) 공급자를 부른다. 공급자
  오류는 「오류 가름」 표대로 전이(`mark_invalid`)·`Transient`·`Rejected` 로 나눈다.
- `list_folders`·`delta`·`ack_delta`·`get_message` — 받기 길(`Mail.Read` 가 있는 Microsoft 줄만).
  `delta` 는 시작점(`cursors`)을 쓰지 않고 `ack_delta` 가 앱이 처리한 뒤에야 쓴다 — ack 전에
  실패하면 같은 쪽을 다시 받는다(최소 한 번).

토큰·client secret 은 어떤 오류·감사·로그에도 싣지 않는다(공급자 오류는 상태·짧은 코드만).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.crypto import salted_hmac

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import (
    FeatureUnavailable,
    KitError,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
    Transient,
)
from sandcorp_kit.core.events import emit
from sandcorp_kit.core.ids import token_urlsafe
from sandcorp_kit.core.outbound import OutboundFailed
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scoped import get_scoped
from sandcorp_kit.mailbox import conf
from sandcorp_kit.mailbox.client import client
from sandcorp_kit.mailbox.events import CONNECTION_INVALIDATED
from sandcorp_kit.mailbox.models import (
    SCOPE_MANAGE,
    SCOPE_READ,
    MailConnection,
    MailConnectState,
    Provider,
)
from sandcorp_kit.mailbox.provider import (
    DsnReport,
    Folder,
    Message,
    MessageHead,
    ProviderError,
    Tokens,
)
from sandcorp_kit.mailbox.signals import connection_invalidated
from sandcorp_kit.mailbox.states import CONNECTIONS
from sandcorp_kit.perm.check import Denied, check, require
from sandcorp_kit.perm.effective import with_scopes

logger = logging.getLogger("sandcorp_kit.mailbox")

AUDIT_CONNECTED = "mailbox.connected"
AUDIT_RECONNECTED = "mailbox.reconnected"
AUDIT_SCOPE_EXTENDED = "mailbox.scope_extended"
AUDIT_DISCONNECTED = "mailbox.disconnected"
AUDIT_INVALIDATED = "mailbox.invalidated"
AUDIT_ACCOUNT_TAKEN = "mailbox.account_taken"

# 만료 직전 갱신 여유(초) — 이 안으로 남았으면 새로 받는다.
ACCESS_MARGIN = 60

# Microsoft 첫 연결 범위. 공급자가 돌려주는 표기(`https://graph.microsoft.com/Mail.Send`)와
# 견줄 때는 앞 주소를 떼고 소문자로 맞춘다.
MICROSOFT_CONNECT_SCOPES = ("openid", "offline_access", "User.Read", "Mail.Send")
_MICROSOFT_REQUIRED = frozenset({"user.read", "mail.send"})
# 받기(폴더 목록·delta·메일 읽기)에 필요한 범위 — 범위 늘리기로 받는다.
MAIL_READ = "Mail.Read"
_GRAPH_PREFIX = "https://graph.microsoft.com/"

# Google 은 계정 식별에 ID 토큰(`openid email`)만 쓰고 보내기에 `gmail.send` 하나만 받는다.
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GOOGLE_CONNECT_SCOPES = ("openid", "email", GMAIL_SEND_SCOPE)
_GOOGLE_REQUIRED = frozenset({GMAIL_SEND_SCOPE})
_CONNECT_SCOPES = {
    Provider.MICROSOFT: MICROSOFT_CONNECT_SCOPES,
    Provider.GOOGLE: GOOGLE_CONNECT_SCOPES,
}

# 관리자 동의가 필요하다는 Microsoft 오류 코드(`error_description` 앞머리).
_ADMIN_CONSENT_CODES = ("AADSTS65001", "AADSTS90094")

_SIGNING_SALT = "sandcorp_kit.mailbox.state"

# 콜백이 브라우저에 돌려주는 실패 이유.
STATE_MISMATCH = "state_mismatch"
CANCELLED = "cancelled"
PROVIDER_ERROR = "provider_error"
SCOPE_MISSING = "scope_missing"
ACCOUNT_TAKEN = "account_taken"
ALREADY_CONNECTED = "already_connected"
ADMIN_CONSENT_REQUIRED = "admin_consent_required"
ACCOUNT_MISMATCH = "account_mismatch"
# 공급자 클라이언트 키 쌍이 없다 — 시작은 `Rejected(code=NOT_CONFIGURED)`, 콜백은 이 이유 코드.
NOT_CONFIGURED = "mailbox_not_configured"

# `mark_invalid` 의 이유(짧은 코드). 토큰 끝점이 준 코드(`invalid_grant`·`consent_required`·
# `AADSTS65001`)는 그대로 쓴다.
REASON_SCOPE_MISSING = "scope_missing"
REASON_FORBIDDEN = "forbidden"
REASON_DOMAIN_POLICY = "domain_policy"
REASON_UNAUTHORIZED = "unauthorized"
# 토큰 끝점이 「사용자가 다시 동의해야 한다」고 답하는 코드.
_REVOKED_GRANT_CODES = frozenset({"invalid_grant", "consent_required", "AADSTS65001"})
# Graph 가 동의·범위 문제로 403 에 싣는 오류 코드(`error.code`) — 다시 연결해야 풀린다.
_CONSENT_DENIED_CODES = frozenset(
    {"ErrorAccessDenied", "Authorization_RequestDenied", "ErrorInsufficientPermissions"}
)
# Google 이 호출 한도 때문에 403 으로 주는 이유 — 기다렸다 다시 하면 된다.
_RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})


class _Failed(Exception):
    """콜백 진행 중 이유 하나로 끝낸다 — 이유 코드만 든다."""

    def __init__(self, reason: str, extra: Mapping[str, str] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.extra = dict(extra or {})


# --- state ---


def session_hash(session_key: str | None) -> str:
    if not session_key:
        raise NotPermitted("세션이 있어야 연결을 시작할 수 있다", code="session_required")
    return hashlib.sha256(session_key.encode()).hexdigest()


def _sign(nonce: str) -> str:
    return salted_hmac(_SIGNING_SALT, nonce, algorithm="sha256").hexdigest()


def _nonce_of(state: str) -> str | None:
    """서명이 맞으면 nonce, 아니면 None(상수 시간 비교)."""
    nonce, dot, signature = state.partition(".")
    if not dot or not nonce or not signature:
        return None
    return nonce if hmac.compare_digest(signature, _sign(nonce)) else None


def configured_providers() -> list[str]:
    """연결을 시작할 수 있는(클라이언트 키 쌍이 완전한) 공급자 — 화면이 단추를 숨길 때 쓴다.

    `microsoft`·`google` 순서. 키가 없는 공급자로 시작하면 `Rejected`(`mailbox_not_configured`)."""
    have = client.configured_providers()
    return [item for item in (Provider.MICROSOFT, Provider.GOOGLE) if item.value in have]


def _require_configured(provider: str) -> None:
    if provider not in client.configured_providers():
        raise Rejected(
            f"공급자 {provider!r} 의 클라이언트 키가 설정되지 않아 연결할 수 없다",
            code="mailbox_not_configured",
        )


def start_connect(principal: Principal, *, session_key: str | None, provider: str) -> str:
    """연결을 시작한다 — `mailbox.manage`. 공급자 authorize 주소(`state` 가 실린)를 돌려준다."""
    require(principal, SCOPE_MANAGE)
    if provider not in _CONNECT_SCOPES:
        raise Rejected(f"공급자 {provider!r} 는 아직 지원하지 않는다", code="mailbox_not_allowed")
    return _begin(
        principal,
        session_key,
        provider,
        intent=MailConnectState.Intent.CONNECT,
        scopes=_CONNECT_SCOPES[Provider(provider)],
    )


def start_reconnect(principal: Principal, *, session_key: str | None, connection_id: str) -> str:
    """같은 계정으로 다시 연결을 시작한다 — `mailbox.manage`. 요청 범위는 줄의 `scopes`.

    줄이 이 테넌트 것이 아니면 `NotFound`, 끊은 줄은 `Rejected`(`mailbox_not_allowed`)."""
    require(principal, SCOPE_MANAGE)
    line = _own(connection_id)
    if line.status == MailConnection.Status.DISCONNECTED:
        raise Rejected("끊은 연결은 다시 연결할 수 없다", code="mailbox_not_allowed")
    return _begin(
        principal,
        session_key,
        line.provider,
        intent=MailConnectState.Intent.RECONNECT,
        scopes=_reconnect_scopes(line),
        connection=line,
    )


def start_extend(principal: Principal, *, session_key: str | None, connection_id: str) -> str:
    """범위를 늘린다(`Mail.Read`) — `mailbox.manage`. Microsoft 줄만, 요청 범위는 줄의 `scopes` 에
    `Mail.Read` 를 더한 것. 줄이 이 테넌트 것이 아니면 `NotFound`, Google 줄·끊은 줄은
    `Rejected`(`mailbox_not_allowed`)."""
    require(principal, SCOPE_MANAGE)
    line = _own(connection_id)
    if line.provider != Provider.MICROSOFT or line.status == MailConnection.Status.DISCONNECTED:
        raise Rejected("이 연결은 범위를 늘릴 수 없다", code="mailbox_not_allowed")
    scopes = _reconnect_scopes(line)
    if MAIL_READ.lower() not in {item.lower() for item in scopes}:
        scopes.append(MAIL_READ)
    return _begin(
        principal,
        session_key,
        line.provider,
        intent=MailConnectState.Intent.EXTEND,
        scopes=scopes,
        connection=line,
    )


def _own(connection_id: str) -> MailConnection:
    """문맥 테넌트의 줄 — 없거나 다른 테넌트 것이면 `NotFound`(있는지도 알리지 않는다)."""
    line = MailConnection.objects.filter(pk=connection_id).first()
    if line is None:
        raise NotFound(f"연결 {connection_id} 이(가) 없다")
    return line


def _reconnect_scopes(line: MailConnection) -> list[str]:
    """줄이 이미 가진 범위에, 갱신 토큰·ID 토큰에 필요한 기본 범위를 더한다."""
    base = ("openid", "offline_access") if line.provider == Provider.MICROSOFT else ("openid",)
    held = {item.lower() for item in line.scopes}
    return [item for item in base if item not in held] + list(line.scopes)


def _begin(
    principal: Principal,
    session_key: str | None,
    provider: str,
    *,
    intent: str,
    scopes: Sequence[str],
    connection: MailConnection | None = None,
) -> str:
    if principal.user_id is None:
        raise NotPermitted("사람 계정만 연결을 시작한다", code="mailbox_not_allowed")
    _require_configured(provider)
    nonce = token_urlsafe(24)
    # 만료됐거나 이미 쓴 state 줄은 다시 쓰이지 않는다 — 시작할 때 치운다
    MailConnectState.objects.filter(Q(expires_at__lte=now()) | Q(used_at__isnull=False)).delete()
    MailConnectState.objects.create(
        nonce=nonce,
        tenant=current_tenant(),
        started_by=principal.user_id,
        session_hash=session_hash(session_key),
        provider=provider,
        intent=intent,
        connection=connection,
        expires_at=now() + timedelta(seconds=conf.state_ttl()),
    )
    return client.authorize_url(
        provider,
        redirect_uri=conf.redirect_uri(),
        state=f"{nonce}.{_sign(nonce)}",
        scopes=scopes,
    )


def list_connections(principal: Principal) -> list[MailConnection]:
    """문맥 테넌트의 연결 줄(끊은 줄 포함, 연결 순) — `mailbox.read`. 토큰·`cursors`·
    `live_account_key` 는 부르는 쪽이 싣지 않는다."""
    require(principal, SCOPE_READ)
    return list(MailConnection.objects.order_by("connected_at", "pk"))


# --- 콜백 ---


def _consume(state: str) -> MailConnectState:
    """서명·존재·기한을 보고 `used_at` 을 조건부 UPDATE 로 한 번만 쓴다. 틀리면 `state_mismatch`."""
    nonce = _nonce_of(state)
    if nonce is None:
        raise _Failed(STATE_MISMATCH)
    # 콜백은 테넌트 문맥이 없다 — 테넌트는 이 줄에서만 읽는다.
    row = MailConnectState.objects.select_related("tenant").filter(nonce=nonce).first()
    if row is None or row.expires_at <= now():
        raise _Failed(STATE_MISMATCH)
    taken = MailConnectState.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=now())
    if taken != 1:
        raise _Failed(STATE_MISMATCH)
    return row


def _check_actor(
    row: MailConnectState,
    session_key: str | None,
    principal_of: Callable[[], Principal | None],
) -> None:
    """세션 해시 일치, 세션 주체가 시작한 사람이고 아직 `mailbox.manage` 를 가진다."""
    if not session_key or not hmac.compare_digest(session_hash(session_key), row.session_hash):
        raise _Failed(STATE_MISMATCH)
    try:
        principal = principal_of()
    except KitError:  # 멤버십이 없거나 막힘
        raise _Failed(STATE_MISMATCH) from None
    if principal is None or principal.user_id != row.started_by:
        raise _Failed(STATE_MISMATCH)
    if isinstance(check(with_scopes(principal), SCOPE_MANAGE), Denied):
        raise _Failed(STATE_MISMATCH)


def _provider_outcome(row: MailConnectState, params: Mapping[str, str]) -> None:
    """공급자가 오류로 돌려보냈으면 이유로 끝낸다 — `error_description` 은 어디에도 싣지 않는다.

    Microsoft 의 관리자 동의 오류(`AADSTS65001`·`90094`)는 `access_denied` 로도 오므로 그보다 먼저
    가른다."""
    error = params.get("error")
    if error:
        description = params.get("error_description", "").strip()
        if row.provider == Provider.MICROSOFT and description.startswith(_ADMIN_CONSENT_CODES):
            # 동의 뒤에는 앱 화면(`RETURN_URL`)으로 온다 — 성공엔 `code` 가 없어 콜백이 못 받는다.
            consent = client.admin_consent_url(row.provider, redirect_uri=conf.return_url())
            raise _Failed(ADMIN_CONSENT_REQUIRED, {"consent_url": consent})
        raise _Failed(CANCELLED if error == "access_denied" else PROVIDER_ERROR)
    if not params.get("code"):
        raise _Failed(PROVIDER_ERROR)


def _graph_scopes(granted: tuple[str, ...]) -> list[str]:
    return [
        item[len(_GRAPH_PREFIX) :] if item.lower().startswith(_GRAPH_PREFIX) else item
        for item in granted
    ]


def _exchange(row: MailConnectState, code: str) -> Tokens:
    try:
        tokens = client.exchange_code(row.provider, code=code, redirect_uri=conf.redirect_uri())
    except (ProviderError, OutboundFailed):
        raise _Failed(PROVIDER_ERROR) from None
    if not tokens.refresh_token:
        raise _Failed(PROVIDER_ERROR)
    required = _required(row.provider)
    if row.intent == MailConnectState.Intent.EXTEND:  # 늘리기는 `Mail.Read` 도 받아야 한다
        required = required | {MAIL_READ.lower()}
    if not _granted(row.provider, tokens) >= required:
        raise _Failed(SCOPE_MISSING)  # 토큰은 버린다(저장하지 않는다)
    return tokens


def _required(provider: str) -> frozenset[str]:
    return _GOOGLE_REQUIRED if provider == Provider.GOOGLE else _MICROSOFT_REQUIRED


def _granted(provider: str, tokens: Tokens) -> set[str]:
    """허락받은 범위(Microsoft 는 `Mail.Send` 꼴로 줄여 소문자, Google 은 주소 그대로)."""
    if provider == Provider.GOOGLE:
        return set(tokens.scopes)
    return {name.lower() for name in _graph_scopes(tokens.scopes)}


def _stored_scopes(provider: str, tokens: Tokens) -> list[str]:
    return list(tokens.scopes) if provider == Provider.GOOGLE else _graph_scopes(tokens.scopes)


def _connect(row: MailConnectState, tokens: Tokens) -> MailConnection:
    """계정을 식별하고 줄을 쓴다(한 트랜잭션, 줄 tenant == `state.tenant`)."""
    try:
        profile = client.profile(row.provider, tokens)
    except (ProviderError, OutboundFailed):
        raise _Failed(PROVIDER_ERROR) from None
    key = f"{row.provider}:{profile.account_id}"
    held = (
        MailConnection.unscoped(reason="mailbox 계정 유일 검사")
        .filter(live_account_key=key)
        .values_list("tenant_id", flat=True)
        .first()
    )
    if held is not None:
        _taken(row, held)
    moment = now()
    created = MailConnection(
        provider=row.provider,
        address=profile.address,
        account_id=profile.account_id,
        live_account_key=key,
        refresh_token=tokens.refresh_token,
        access_token=tokens.access_token,
        access_expires_at=moment + timedelta(seconds=tokens.expires_in),
        scopes=_stored_scopes(row.provider, tokens),
        connected_by=row.started_by,
        connected_at=moment,
    )
    CONNECTIONS.check_initial(MailConnection.Status.CONNECTED, created)
    try:
        with transaction.atomic():
            created.save(force_insert=True)
            record_change(
                AUDIT_CONNECTED,
                target_type="mailbox_connection",
                target_id=created.pk,
                changes={},
                meta={"provider": created.provider, "address": created.address},
            )
    except IntegrityError:  # 동시에 같은 계정이 먼저 들어갔다
        raise _Failed(ACCOUNT_TAKEN) from None
    return created


def _reconnect(row: MailConnectState, tokens: Tokens) -> MailConnection:
    """(`reconnect`·`extend` 가 같은 길) 같은 계정이면 줄에 토큰·만료·`scopes` 를 쓴다(줄 잠금 안 —
    갱신과 같은 줄을 동시에 쓰지 않는다). `needs_reconnect` 면 `reconnect` 간선으로 돌아온다."""
    try:
        profile = client.profile(row.provider, tokens)
    except (ProviderError, OutboundFailed):
        raise _Failed(PROVIDER_ERROR) from None
    with transaction.atomic():
        # 테넌트 문맥 안의 기본 관리자라 다른 테넌트 줄은 보이지 않는다(줄 tenant == state.tenant).
        line = MailConnection.objects.select_for_update().filter(pk=row.connection_id).first()
        # 시작한 뒤 끊긴 줄에는 쓰지 않는다(전용 이유는 후속 후보).
        if line is None or line.status == MailConnection.Status.DISCONNECTED:
            raise _Failed(STATE_MISMATCH)
        if line.provider != row.provider or line.account_id != profile.account_id:
            raise _Failed(ACCOUNT_MISMATCH)
        old = line.status
        held = {item.lower() for item in line.scopes}
        line.access_token = tokens.access_token
        line.refresh_token = tokens.refresh_token
        line.access_expires_at = now() + timedelta(seconds=tokens.expires_in)
        line.scopes = _stored_scopes(row.provider, tokens)
        line.save(update_fields=["access_token", "refresh_token", "access_expires_at", "scopes"])
        if old == MailConnection.Status.NEEDS_RECONNECT:
            CONNECTIONS.transition_or_raise(
                MailConnection.objects, line.pk, "reconnect", reason="", reason_at=None
            )
            line.refresh_from_db(fields=["status", "reason", "reason_at"])
        meta: dict[str, object] = {"provider": line.provider}
        extend = row.intent == MailConnectState.Intent.EXTEND
        if extend:
            meta["added"] = [item for item in line.scopes if item.lower() not in held]
        record_change(
            AUDIT_SCOPE_EXTENDED if extend else AUDIT_RECONNECTED,
            target_type="mailbox_connection",
            target_id=line.pk,
            changes={"status": (old, line.status)},
            meta=meta,
        )
    return line


def _taken(row: MailConnectState, holder_tenant_id: str) -> None:
    if holder_tenant_id == row.tenant_id:
        raise _Failed(ALREADY_CONNECTED)
    record_security(AUDIT_ACCOUNT_TAKEN, "other_tenant", meta={"provider": row.provider})
    raise _Failed(ACCOUNT_TAKEN)


def _redirect(outcome: Mapping[str, str]) -> str:
    base = conf.return_url()
    joiner = "&" if urllib.parse.urlsplit(base).query else "?"
    return base + joiner + urllib.parse.urlencode(outcome)


def finish_callback(
    params: Mapping[str, str],
    *,
    session_key: str | None,
    principal_of: Callable[[], Principal | None],
) -> str:
    """콜백 한 번 — 브라우저를 보낼 주소(`RETURN_URL?mailbox=…`). 이유 코드만 싣는다.

    state 가 서명·기한·1회를 통과하고 세션 주체가 시작한 사람으로 확인된 뒤의 끝(성공·실패 모두)에는
    `intent` 와 — 있으면 — `connection` 을 더한다. 둘 다 state 줄에 묶인 값(새 연결의 성공이면
    방금 쓴 줄)이고 다른 테넌트의 줄은 어떤 경우에도 싣지 않는다. 확인 전의 실패
    (`state_mismatch`)에는 싣지 않는다 — state 만 쥔 다른 사람에게 시작한 쪽의 줄을 알리지 않는다.

    `principal_of` 는 세션 주체를 **테넌트 문맥 안에서** 만든다(요청 객체는 넘기지 않는다)."""
    bound: dict[str, str] = {}
    try:
        row = _consume(params.get("state", ""))
        with with_tenant(row.tenant):
            _check_actor(row, session_key, principal_of)
            bound["intent"] = row.intent
            if row.connection_id is not None:  # reconnect·extend — 시작할 때 이 테넌트 줄로 묶었다
                bound["connection"] = str(row.connection_id)
            if row.provider not in client.configured_providers():
                raise _Failed(NOT_CONFIGURED)
            _provider_outcome(row, params)
            tokens = _exchange(row, params["code"])
            if row.intent == MailConnectState.Intent.CONNECT:
                connection = _connect(row, tokens)
                bound["connection"] = str(connection.pk)
            else:  # reconnect·extend — 같은 계정이면 토큰·만료·scopes 를 쓴다
                connection = _reconnect(row, tokens)
    except _Failed as failed:
        return _redirect({"mailbox": "error", "reason": failed.reason, **bound, **failed.extra})
    logger.info("mailbox connected id=%s", connection.pk)
    return _redirect({"mailbox": "connected", **bound})


# --- 접근 토큰·보내기 ---


def _unavailable(retry_after: int | None = None) -> Transient:
    return Transient(
        "공급자가 지금 응답하지 못한다", code="mailbox_unavailable", retry_after=retry_after
    )


def _gone(line: MailConnection) -> NotPermitted:
    """공급자를 부를 수 없는 줄 — 다시 연결해야 하거나 끊었다."""
    if line.status == MailConnection.Status.DISCONNECTED:
        return NotPermitted("끊은 연결이다", code="mailbox_disconnected")
    return NotPermitted("다시 연결해야 한다", code="mailbox_reconnect_needed")


def _usable(connection: MailConnection) -> None:
    if connection.tenant_id != current_tenant().pk:
        raise NotFound(f"연결 {connection.pk} 이(가) 없다")
    if connection.status != MailConnection.Status.CONNECTED:
        raise _gone(connection)


def _invalidate(line: MailConnection, reason: str) -> NotPermitted:
    """`mark_invalid` — 전이·감사·신호는 한 트랜잭션, 1행이 바뀔 때만(이미 넘어간 줄은 조용히).

    갱신 줄 잠금 안에서 불러도 되고(같은 트랜잭션) 밖에서 불러도 된다. 올릴 오류를 돌려준다."""
    with transaction.atomic():
        old = line.status
        moment = now()
        changed = CONNECTIONS.transition(
            MailConnection.objects, line.pk, "mark_invalid", reason=reason, reason_at=moment
        )
        line.refresh_from_db(fields=["status", "reason", "reason_at"])
        if changed == 1:
            record_change(
                AUDIT_INVALIDATED,
                target_type="mailbox_connection",
                target_id=line.pk,
                changes={"status": (old, line.status)},
                meta={"provider": line.provider, "reason": reason},
            )
            emit(
                CONNECTION_INVALIDATED,
                payload={"connection": str(line.pk), "reason": reason},
                aggregate=line,
                signal=connection_invalidated,
                sender=MailConnection,
                signal_kwargs={"connection": line, "reason": reason},
            )
    logger.info("mailbox invalidated id=%s reason=%s", line.pk, reason)
    return _gone(line)


def _token_failure(line: MailConnection, error: ProviderError) -> KitError:
    """토큰 끝점 오류(갱신) → 동의 철회면 `mark_invalid`, 아니면 갈래별 오류(전이 없음)."""
    if error.error in _REVOKED_GRANT_CODES:
        return _invalidate(line, error.error)
    return _plain_failure(error)


def _plain_failure(error: ProviderError) -> KitError:
    """상태를 바꾸지 않는 갈래 — 429·5xx 는 `Transient`(`Retry-After` 실음), 그 밖 4xx 는
    `Rejected`. 응답 본문은 싣지 않는다."""
    if error.status == 429 or error.status >= 500:
        return _unavailable(error.retry_after)
    return Rejected(f"공급자가 요청을 거부했다(HTTP {error.status})", code="mailbox_bad_request")


def _api_failure(line: MailConnection, error: ProviderError) -> KitError:
    """공급자 API(보내기·조회) 오류 → 「오류 가름」 표. 401 은 강제 갱신 뒤에도 401 일 때만 온다."""
    if error.status == 401:
        return _invalidate(line, REASON_UNAUTHORIZED)
    if error.status == 403:
        if line.provider == Provider.MICROSOFT:
            # Graph 403 중 동의·범위가 빠진 코드만 다시 연결이 답이다 — `ErrorSendAsDenied` 같은
            # 그 밖의 403 은 이 요청만의 거부라 줄을 그대로 둔다(`Rejected`).
            if error.error in _CONSENT_DENIED_CODES:
                return _invalidate(line, REASON_FORBIDDEN)
            return _plain_failure(error)
        if error.error in _RATE_LIMIT_REASONS:
            return _unavailable(error.retry_after)
        if error.error == "domainPolicy":  # Workspace 관리자가 이 앱을 막았다
            return _invalidate(line, REASON_DOMAIN_POLICY)
    return _plain_failure(error)


def _fresh(line: MailConnection) -> bool:
    expires = line.access_expires_at
    return bool(line.access_token) and (
        expires is not None and expires - timedelta(seconds=ACCESS_MARGIN) > now()
    )


def _renew(line: MailConnection) -> KitError | None:
    """공급자에서 새 접근 토큰을 받아 줄에 쓴다(줄 잠금 안). 실패하면 올릴 오류를 돌려준다."""
    try:
        tokens = client.refresh(line.provider, refresh_token=line.refresh_token, scopes=line.scopes)
    except ProviderError as error:
        return _token_failure(line, error)
    except OutboundFailed:  # 시간 초과·끊김 — 갱신은 효과가 없다
        return _unavailable()
    if tokens.scopes and not _granted(line.provider, tokens) >= _required(line.provider):
        return _invalidate(line, REASON_SCOPE_MISSING)
    line.access_token = tokens.access_token
    line.access_expires_at = now() + timedelta(seconds=tokens.expires_in)
    if tokens.refresh_token:  # Microsoft 는 새 갱신 토큰을 줄 수 있다 — 같은 트랜잭션에 쓴다
        line.refresh_token = tokens.refresh_token
    line.save(update_fields=["access_token", "access_expires_at", "refresh_token"])
    return None


def ensure_access(connection: MailConnection, *, force: bool = False) -> str:
    """접근 토큰을 돌려준다 — 줄을 잠그고 다시 읽어 아직 유효하면(만료 60초 전까지) 그대로,
    아니면 갱신해 쓴다. 동시에 둘이 와도 공급자 호출은 한 번이다. `force` 는 401 뒤의 강제 갱신.

    실패는 잠금 트랜잭션을 커밋한 뒤 올린다(전이가 남는다)."""
    _usable(connection)
    failure: KitError | None = None
    with transaction.atomic():
        line = MailConnection.objects.select_for_update().filter(pk=connection.pk).first()
        if line is None:
            raise NotFound(f"연결 {connection.pk} 이(가) 없다")
        _usable(line)  # 잠금을 기다리는 사이 끊겼거나 무효가 됐을 수 있다
        if force or not _fresh(line):
            failure = _renew(line)
    # 부른 쪽이 든 줄 객체도 새 값으로(상태 칸은 DB 에서 다시 읽는다 — 전이표만 쓴다).
    connection.refresh_from_db(
        fields=[
            "access_token",
            "refresh_token",
            "access_expires_at",
            "scopes",
            "status",
            "reason",
            "reason_at",
        ]
    )
    if failure is not None:
        raise failure
    return line.access_token


def _send(connection: MailConnection, token: str, mime: bytes, reply_to: str | None) -> str | None:
    try:
        return client.send_mime(
            connection.provider, access_token=token, mime=mime, reply_to=reply_to
        )
    except OutboundFailed as failed:
        if failed.effect == "possible":  # 요청을 보낸 뒤 — 보냈는지 모른다
            raise NeedsHuman("보내기 결과를 알 수 없다", code="mailbox_send_unknown") from None
        raise _unavailable() from None


def send_mime(connection: MailConnection, mime: bytes, reply_to: str | None = None) -> str | None:
    """MIME 한 통을 보낸다(Graph `sendMail`·Gmail `messages.send`). Graph 는 보낸 메일 id 를 주지
    않아 `None`. `reply_to`(받은 메시지의 Graph id)가 있으면 Graph 는 그 메시지에 답장
    (`messages/{id}/reply`, MIME) — Gmail 은 MIME 의 `In-Reply-To` 로 이어져 `reply_to` 를 안 쓴다.

    401 이면 갱신을 한 번 강제하고 같은 호출을 다시 한다 — 그래도 401 이면 `needs_reconnect`.
    요청을 보낸 뒤 시간 초과·끊김이면 효과를 모른다 — `NeedsHuman`(`mailbox_send_unknown`)."""
    return _authorized(connection, lambda token: _send(connection, token, mime, reply_to))


def _authorized[T](connection: MailConnection, call: Callable[[str], T]) -> T:
    """접근 토큰을 갖춰 `call` 을 부른다. 401 이면 갱신을 한 번 강제하고 같은 호출을 다시 한다 —
    그래도 401 이면 `needs_reconnect`. 그 밖 공급자 오류는 「오류 가름」 표대로."""
    token = ensure_access(connection)
    try:
        return call(token)
    except ProviderError as error:
        if error.status != 401:
            raise _api_failure(connection, error) from None
    token = ensure_access(connection, force=True)
    try:
        return call(token)
    except ProviderError as error:
        raise _api_failure(connection, error) from None


# --- 받기(Microsoft, `Mail.Read`) ---


@dataclass(frozen=True, slots=True)
class DeltaPage:
    """`delta` 한 번의 결과 — `items`(머리만), `cursor`(앱이 처리한 뒤 `ack_delta` 에 넘긴다),
    `truncated`(끊긴 기간이 `GAP_DAYS` 보다 길어 그 앞 메일을 못 받았다), `more`(쪽 상한에서
    멈췄다 — 처리하고 `ack_delta` 한 뒤 다시 부르면 이어 받는다)."""

    items: tuple[MessageHead, ...]
    cursor: str = field(repr=False)
    truncated: bool = False
    more: bool = False


class _SyncGone(Exception):
    """시작점이 만료됐다(Graph 410 `syncStateNotFound`)."""


# 못 끝낸 묶음의 `cursor` 는 `<ok_at>|~<연 시각>|<이어받기 주소>`, 끝난 묶음은 `<연 시각>|<시작점>`.
_OPEN = "~"

# 한 호출이 따라가는 쪽 수의 상한 — 넘으면 거기까지만 돌려주고(`more`) 다음 호출이 이어 받는다.
_MAX_PAGES = 1000


def _no_read() -> FeatureUnavailable:
    error = FeatureUnavailable("mailbox", "읽으려면 Microsoft 연결에 Mail.Read 가 있어야 한다")
    error.code = "mailbox_no_read"
    return error


def _readable(connection: MailConnection) -> MailConnection:
    """읽기 전에 — 이 테넌트의 연결이고 쓸 수 있고(`needs_reconnect`·끊김은 `NotPermitted`),
    `Mail.Read` 가 있는 Microsoft 줄이다(아니면 `mailbox_no_read`). 줄을 DB 에서 다시 읽는다."""
    _usable(connection)
    line = MailConnection.objects.filter(pk=connection.pk).first()
    if line is None:
        raise NotFound(f"연결 {connection.pk} 이(가) 없다")
    _usable(line)
    if line.provider != Provider.MICROSOFT or MAIL_READ.lower() not in {
        item.lower() for item in line.scopes
    }:
        raise _no_read()
    return line


def _read[T](connection: MailConnection, call: Callable[[str], T]) -> T:
    """읽기 호출 — 시간 초과·끊김은 읽기라 다시 해도 되는 `Transient`."""

    def guarded(token: str) -> T:
        try:
            return call(token)
        except OutboundFailed:
            raise _unavailable() from None

    return _authorized(connection, guarded)


def list_folders(connection: MailConnection) -> list[Folder]:
    """Graph `me/mailFolders` — 끝까지 이어받은 최상위 폴더."""
    line = _readable(connection)
    return _read(
        line,
        lambda token: client.list_folders(line.provider, access_token=token),
    )


def get_message(connection: MailConnection, message_id: str) -> Message:
    """Graph `messages/{id}` — 머리·제목·본문."""
    line = _readable(connection)
    return _read(
        line,
        lambda token: client.get_message(line.provider, access_token=token, message_id=message_id),
    )


def _aware(moment: datetime, name: str) -> datetime:
    if moment.tzinfo is None:
        raise Rejected(f"{name} 은(는) 시간대가 있는 시각이어야 한다", code="invalid_args")
    return moment


def find_dsn(connection: MailConnection, since: datetime) -> list[DsnReport]:
    """받은편지함에서 `since` 뒤에 온 배달 실패 보고(DSN)와 거기 든 원 메일 머리(`Message-ID`·
    `In-Reply-To`·받는 이). 없으면 빈 목록, 여럿이면 모두(오래된 것부터 아님 — 공급자 순서 그대로가
    아니라 받은 시각 오름차순)."""
    moment = _aware(since, "since")
    line = _readable(connection)
    found = _read(
        line, lambda token: client.find_dsn(line.provider, access_token=token, since=moment)
    )
    return sorted(found, key=lambda report: report.received_at or moment)


def find_sent(
    connection: MailConnection,
    *,
    to: str,
    in_reply_to: str | None = None,
    conversation_id: str | None = None,
    window: tuple[datetime, datetime],
) -> list[MessageHead]:
    """보낸편지함의 시각 창(`window` = 시작·끝) 안 메일 중 받는 이(To·Cc·Bcc)에 `to` 가
    있고(주소 대소문자 무시), 준 것이면 `In-Reply-To`·`conversationId` 도 같은 것을 모두
    돌려준다(보낸 시각 오름차순). 0·1·여럿 모두 정상 — 몇 통이면 보낸 것인지의 판정은 앱이 한다
    (보내기가 효과 미상일 때)."""
    since, until = (_aware(window[0], "window"), _aware(window[1], "window"))
    if until < since:
        raise Rejected("window 의 끝이 시작보다 앞선다", code="invalid_args")
    wanted = to.strip().lower()
    if not wanted:
        raise Rejected("to 가 비었다", code="invalid_args")
    line = _readable(connection)
    heads = _read(
        line,
        lambda token: client.find_sent(line.provider, access_token=token, since=since, until=until),
    )
    matched = [
        head
        for head in heads
        if wanted in {address.lower() for address in (*head.to, *head.cc, *head.bcc)}
        and (in_reply_to is None or head.in_reply_to == in_reply_to)
        and (conversation_id is None or head.conversation_id == conversation_id)
    ]
    return sorted(matched, key=lambda head: head.received_at or since)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _cursor_entry(line: MailConnection, folder: str) -> dict[str, str]:
    """DB 에 있는 그 폴더의 시작점 칸(`link`·`ok_at` 또는 `since`) — 부른 객체는 낡았을 수 있다."""
    stored = MailConnection.objects.filter(pk=line.pk).values_list("cursors", flat=True).first()
    entry = stored.get(folder) if isinstance(stored, dict) else None
    return dict(entry) if isinstance(entry, dict) else {}


def _remember_start(line: MailConnection, folder: str, moment: datetime) -> datetime:
    """시작점이 없고 앱이 `since` 도 주지 않은 첫 호출 — 그 시각을 적어 둔다. 다음 호출(ack 전
    실패)도 같은 시각부터 받아야 그 사이 메일을 잃지 않는다."""
    with transaction.atomic():
        locked = get_scoped(MailConnection, line.pk, lock=True)
        entry = locked.cursors.get(folder)
        if isinstance(entry, dict) and entry.get("since"):
            return datetime.fromisoformat(str(entry["since"]))
        locked.cursors = {**locked.cursors, folder: {"since": _stamp(moment)}}
        locked.save(update_fields=["cursors"])
    return moment


def _walk(
    line: MailConnection, folder: str, token: str, link: str | None, since: datetime | None
) -> tuple[tuple[MessageHead, ...], str, bool]:
    """`link`(없으면 `since` 부터 새 delta)에서 시작해 시작점(deltaLink)이 나올 때까지, 또는 쪽
    상한까지 받는다. `(머리, 다음 주소, 끝났나)` — 못 끝냈으면 주소는 이어받기(nextLink). 410 은
    `_SyncGone`."""
    items: list[MessageHead] = []
    for _ in range(_MAX_PAGES):
        try:
            chunk = client.delta_page(
                line.provider, access_token=token, folder=folder, link=link, since=since
            )
        except ProviderError as error:
            if error.status == 410:
                raise _SyncGone from None
            raise
        items.extend(chunk.items)
        if not chunk.next_link:
            if not chunk.delta_link:  # 끝인데 시작점이 없다 — 공급자 응답이 틀렸다
                raise ProviderError(200, "invalid_response")
            return tuple(items), chunk.delta_link, True
        link = chunk.next_link
    return tuple(items), link or "", False


def delta(connection: MailConnection, folder: str, since: datetime | None = None) -> DeltaPage:
    """폴더의 새 메일 머리를 받는다 — 공급자 쪽 끝까지 이어받은 한 묶음.

    시작점(`cursors[folder]`)이 있으면 거기서부터. 없으면 `since`(앱이 폴더를 고른 시각, 기본 첫
    호출 시각 — 적어 둔다)부터 `receivedDateTime ge` 로 연다. 시작점이 만료(410)면
    `max(ok_at, 지금−GAP_DAYS)` 부터 메우고, `ok_at` 이 그보다 오래면 `truncated`. 시작점은
    `ack_delta` 가 쓸 때까지 그대로다 — 앱이 처리하다 실패하면 같은 메일을 다시 받는다."""
    line = _readable(connection)
    fetched = now()
    entry = _cursor_entry(line, folder)
    link = entry.get("link") or None
    start = since
    if link is None and start is None:
        stored = entry.get("since")
        start = datetime.fromisoformat(stored) if stored else _remember_start(line, folder, fetched)
    # 못 끝낸 묶음의 시작점에 붙이는 시각 — 아직 못 받은 메일의 아래 경계(410 뒤 메움의 기준).
    floor = (
        (start or fetched)
        if link is None
        else datetime.fromisoformat(entry.get("ok_at") or _stamp(fetched))
    )
    # 묶음을 연 첫 호출의 시각 — 여러 호출에 걸친 묶음이 끝나면 `ok_at` 은 이것이다(마지막 호출
    # 시각을 쓰면 그 사이에 온 메일이 410 뒤 메움에서 빠진다). 이어받는 중이면 저장된 값.
    opened = (
        datetime.fromisoformat(entry["open_at"])
        if link is not None and entry.get("open_at")
        else fetched
    )
    truncated = False
    try:
        items, new_link, done = _read(
            line, lambda token: _walk(line, folder, token, link, start if link is None else None)
        )
    except _SyncGone:
        if link is None:  # 새로 연 delta 가 410 — 시작점 문제가 아니다
            raise Rejected("공급자가 delta 를 거부했다", code="mailbox_bad_request") from None
        ok_at = entry.get("ok_at")
        horizon = fetched - timedelta(days=conf.gap_days())
        last = datetime.fromisoformat(ok_at) if ok_at else None
        truncated = last is None or last < horizon
        restart = horizon if last is None or truncated else last
        floor = restart
        opened = fetched  # 메우기는 새 묶음이다
        try:
            items, new_link, done = _read(
                line, lambda token: _walk(line, folder, token, None, restart)
            )
        except _SyncGone:
            raise Rejected("공급자가 delta 를 거부했다", code="mailbox_bad_request") from None
    if done:
        return DeltaPage(items, f"{_stamp(opened)}|{new_link}", truncated)
    # 못 끝났다 — `ok_at` 은 아래 경계 그대로, 묶음을 연 시각을 같이 실어 이어받을 때 쓴다
    return DeltaPage(
        items, f"{_stamp(floor)}|{_OPEN}{_stamp(opened)}|{new_link}", truncated, more=True
    )


def ack_delta(connection: MailConnection, folder: str, cursor: str) -> None:
    """앱이 `delta` 의 메일을 처리한 뒤 그 폴더의 시작점·`ok_at`(그 호출을 시작한 시각)을 쓴다. 줄
    잠금 안에서 그 폴더 키만 바꾼다 — 더 낡은 ack 는 시작점을 되돌리지 않는다."""
    _usable(connection)
    stamp, _, link = cursor.partition("|")
    opened = ""
    if link.startswith(_OPEN):  # 못 끝낸 묶음 — 연 시각을 이어받기 주소 앞에서 뗀다
        opened, _, link = link[len(_OPEN) :].partition("|")
    try:
        fetched = datetime.fromisoformat(stamp)
        if opened:
            datetime.fromisoformat(opened)
    except ValueError:
        fetched = None
    if fetched is None or fetched.tzinfo is None or not link:
        raise Rejected("시작점이 올바르지 않다", code="invalid_args")
    with transaction.atomic():
        line = MailConnection.objects.select_for_update().filter(pk=connection.pk).first()
        if line is None:
            raise NotFound(f"연결 {connection.pk} 이(가) 없다")
        if line.status == MailConnection.Status.DISCONNECTED:
            raise _gone(line)
        held = line.cursors.get(folder)
        newer = isinstance(held, dict) and held.get("ok_at") and held.get("link")
        if newer and datetime.fromisoformat(str(held["ok_at"])) > fetched:
            return
        written = {"link": link, "ok_at": _stamp(fetched)}
        if opened:
            written["open_at"] = opened
        line.cursors = {**line.cursors, folder: written}
        line.save(update_fields=["cursors"])


# --- 끊기 ---


def disconnect(principal: Principal, connection_id: str) -> MailConnection:
    """연결을 끊는다 — `mailbox.manage`(관리 명령의 `system` 주체는 스코프 없이).

    줄이 이 테넌트 것이 아니면 `NotFound`, 이미 끊었으면 `IllegalTransition`. Google 은 철회를
    부르고(실패해도 계속, 감사 `revoked=false`), Microsoft 는 앱 단위 철회 API 가 없어 부르지
    않는다. 토큰을 지우고 `live_account_key` 를 비운다."""
    if principal.kind != "system":
        require(principal, SCOPE_MANAGE)
    with transaction.atomic():
        line = MailConnection.objects.select_for_update().filter(pk=connection_id).first()
        if line is None:
            raise NotFound(f"연결 {connection_id} 이(가) 없다")
        CONNECTIONS.check(line.status, "disconnect")
        meta: dict[str, object] = {"provider": line.provider}
        if line.provider == Provider.GOOGLE and line.refresh_token:
            meta["revoked"] = _revoke(line)
        old = line.status
        CONNECTIONS.transition_or_raise(
            MailConnection.objects,
            line.pk,
            "disconnect",
            live_account_key=None,
            refresh_token="",
            access_token="",
            access_expires_at=None,
            reason="",
            reason_at=None,
        )
        line.refresh_from_db()
        record_change(
            AUDIT_DISCONNECTED,
            target_type="mailbox_connection",
            target_id=line.pk,
            changes={"status": (old, line.status)},
            meta=meta,
        )
    return line


def _revoke(line: MailConnection) -> bool:
    """Google 철회 — 실패해도(공급자 오류·끊김) 끊기는 계속한다."""
    try:
        client.revoke(line.provider, token=line.refresh_token)
    except (ProviderError, OutboundFailed):
        return False
    return True
