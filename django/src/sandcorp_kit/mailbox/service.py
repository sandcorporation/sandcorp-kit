"""메일함 연결 서비스(spec/modules/mailbox.md 「OAuth」「토큰 갱신」「공급자 API 감쌈」).

- `start_connect` — state 를 만들고 공급자 authorize 주소를 돌려준다.
- `finish_callback` — 콜백 한 번: state 결속 → 교환 → 계정 식별 → 줄 쓰기. 보낼 주소를 돌려준다.
- `ensure_access`·`send_mime` — 접근 토큰을 갖추고 공급자를 부른다.

토큰·client secret 은 어떤 오류·감사·로그에도 싣지 않는다(공급자 오류는 상태·짧은 코드만).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import urllib.parse
from collections.abc import Callable, Mapping
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils.crypto import salted_hmac

from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import (
    KitError,
    NeedsHuman,
    NotFound,
    NotPermitted,
    Rejected,
    Transient,
)
from sandcorp_kit.core.ids import token_urlsafe
from sandcorp_kit.core.outbound import OutboundFailed
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.mailbox import conf
from sandcorp_kit.mailbox.client import client
from sandcorp_kit.mailbox.models import (
    SCOPE_MANAGE,
    MailConnection,
    MailConnectState,
    Provider,
)
from sandcorp_kit.mailbox.provider import ProviderError, Tokens
from sandcorp_kit.mailbox.states import CONNECTIONS
from sandcorp_kit.perm.check import Denied, check, require
from sandcorp_kit.perm.effective import with_scopes

logger = logging.getLogger("sandcorp_kit.mailbox")

AUDIT_CONNECTED = "mailbox.connected"
AUDIT_ACCOUNT_TAKEN = "mailbox.account_taken"

# 만료 직전 갱신 여유(초) — 이 안으로 남았으면 새로 받는다.
ACCESS_MARGIN = 60

# Microsoft 첫 연결 범위. 공급자가 돌려주는 표기(`https://graph.microsoft.com/Mail.Send`)와
# 견줄 때는 앞 주소를 떼고 소문자로 맞춘다.
MICROSOFT_CONNECT_SCOPES = ("openid", "offline_access", "User.Read", "Mail.Send")
_MICROSOFT_REQUIRED = frozenset({"user.read", "mail.send"})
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


def start_connect(principal: Principal, *, session_key: str | None, provider: str) -> str:
    """연결을 시작한다 — `mailbox.manage`. 공급자 authorize 주소(`state` 가 실린)를 돌려준다."""
    require(principal, SCOPE_MANAGE)
    if provider not in _CONNECT_SCOPES:
        raise Rejected(f"공급자 {provider!r} 는 아직 지원하지 않는다", code="mailbox_not_allowed")
    if principal.user_id is None:
        raise NotPermitted("사람 계정만 연결을 시작한다", code="mailbox_not_allowed")
    nonce = token_urlsafe(24)
    MailConnectState.objects.create(
        nonce=nonce,
        tenant=current_tenant(),
        started_by=principal.user_id,
        session_hash=session_hash(session_key),
        provider=provider,
        intent=MailConnectState.Intent.CONNECT,
        expires_at=now() + timedelta(seconds=conf.state_ttl()),
    )
    return client.authorize_url(
        provider,
        redirect_uri=conf.redirect_uri(),
        state=f"{nonce}.{_sign(nonce)}",
        scopes=_CONNECT_SCOPES[Provider(provider)],
    )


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
    if not _granted(row.provider, tokens) >= _required(row.provider):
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

    `principal_of` 는 세션 주체를 **테넌트 문맥 안에서** 만든다(요청 객체는 넘기지 않는다)."""
    try:
        row = _consume(params.get("state", ""))
        with with_tenant(row.tenant):
            _check_actor(row, session_key, principal_of)
            _provider_outcome(row, params)
            tokens = _exchange(row, params["code"])
            connection = _connect(row, tokens)
    except _Failed as failed:
        return _redirect({"mailbox": "error", "reason": failed.reason, **failed.extra})
    logger.info("mailbox connected id=%s", connection.pk)
    return _redirect({"mailbox": "connected"})


# --- 접근 토큰·보내기 ---


def _provider_failure(error: ProviderError) -> KitError:
    """공급자 오류 → 키트 오류(응답 본문은 싣지 않는다). 갈래 전이 가름은 G03."""
    if error.status == 429 or error.status >= 500:
        return Transient(
            "공급자가 지금 응답하지 못한다",
            code="mailbox_unavailable",
            retry_after=error.retry_after,
        )
    return Rejected(f"공급자가 요청을 거부했다(HTTP {error.status})", code="mailbox_bad_request")


def _usable(connection: MailConnection) -> None:
    if connection.tenant_id != current_tenant().pk:
        raise NotFound(f"연결 {connection.pk} 이(가) 없다")
    if connection.status == MailConnection.Status.NEEDS_RECONNECT:
        raise NotPermitted("다시 연결해야 한다", code="mailbox_reconnect_needed")
    if connection.status == MailConnection.Status.DISCONNECTED:
        raise NotPermitted("끊은 연결이다", code="mailbox_disconnected")


def ensure_access(connection: MailConnection) -> str:
    """접근 토큰을 돌려준다 — 만료 60초 전까지는 저장한 것, 아니면 갱신해 쓴다(잠금은 G03)."""
    _usable(connection)
    held = connection.access_token
    expires = connection.access_expires_at
    if held and expires is not None and expires - timedelta(seconds=ACCESS_MARGIN) > now():
        return held
    try:
        tokens = client.refresh(
            connection.provider, refresh_token=connection.refresh_token, scopes=connection.scopes
        )
    except ProviderError as error:
        raise _provider_failure(error) from None
    connection.access_token = tokens.access_token
    connection.access_expires_at = now() + timedelta(seconds=tokens.expires_in)
    if tokens.refresh_token:  # Microsoft 는 새 갱신 토큰을 줄 수 있다
        connection.refresh_token = tokens.refresh_token
    connection.save(update_fields=["access_token", "access_expires_at", "refresh_token"])
    return connection.access_token


def send_mime(connection: MailConnection, mime: bytes) -> str | None:
    """MIME 한 통을 보낸다(Graph `sendMail`). 보낸 메일 id 는 Graph 가 주지 않아 `None`.

    요청을 보낸 뒤 시간 초과·끊김이면 효과를 모른다 — `NeedsHuman`(`mailbox_send_unknown`)."""
    token = ensure_access(connection)
    try:
        return client.send_mime(connection.provider, access_token=token, mime=mime)
    except ProviderError as error:
        raise _provider_failure(error) from None
    except OutboundFailed as failed:
        if failed.effect == "possible":
            raise NeedsHuman("보내기 결과를 알 수 없다", code="mailbox_send_unknown") from None
        raise
