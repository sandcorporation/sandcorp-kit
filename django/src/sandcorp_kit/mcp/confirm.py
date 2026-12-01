"""`confirm_token` — 2단계 확인(spec/modules/mcp.md 「재확인」).

`confirm=True` 도구는 첫 호출에서 미리보기와 토큰을 내고,
같은 인자로 토큰을 실어 다시 부르면 실행한다.
토큰 = base64url(본문) "." base64url(HMAC-SHA256). 본문은 도구·테넌트·사용자·인자 해시·만료·`jti`.
쓴 `jti` 는 `UsedConfirmToken` 에 남겨 한 번만 쓴다(실행 전에 쓴다 — 실행이 실패해도 다시 못 쓴다).

이것은 **재확인**일 뿐 사람 승인 증거가 아니다 — 같은 클라이언트가 바로 다시 부를 수 있다.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import ClassVar

from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.utils.crypto import constant_time_compare, salted_hmac

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Rejected
from sandcorp_kit.core.principal import Principal

TTL = timedelta(seconds=300)
_SALT = "sandcorp_kit.mcp.confirm"
_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,2048}\.[A-Za-z0-9_-]{1,128}")


class ConfirmRejected(Rejected):
    """확인 토큰을 받지 않았다. 까닭(`reason`)은 보안 기록에만. MCP 감사는 `denied`."""

    code = "invalid_confirm_token"
    status = 400
    audit: ClassVar[str] = "denied"

    def __init__(self, reason: str) -> None:
        super().__init__("확인 토큰이 올바르지 않다 — 미리보기부터 다시 부른다")
        self.reason = reason


def args_digest(arguments: Mapping[str, object]) -> str:
    """검사를 지난 인자(JSON 값)의 정규 해시. 키 순서와 무관."""
    text = json.dumps(
        arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False, cls=DjangoJSONEncoder
    )
    return hashlib.sha256(text.encode()).hexdigest()


def _holder(principal: Principal) -> str:
    """토큰을 묶을 사람 — 사용자 위임이면 `user_id`, 클라이언트 자격이면 클라이언트."""
    return principal.user_id or f"client:{principal.client_id or principal.sub}"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(body: bytes) -> bytes:
    return salted_hmac(_SALT, body, algorithm="sha256").digest()


def issue(tool: str, principal: Principal, digest: str) -> tuple[str, datetime]:
    expires = now() + TTL
    claims = {
        "tool": tool,
        "tenant": principal.tenant_id or "",
        "holder": _holder(principal),
        "args": digest,
        "exp": int(expires.timestamp()),
        "jti": ids.token_hex(16),
    }
    body = json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    return f"{_b64(body)}.{_b64(_sign(body))}", expires


def redeem(token: str, tool: str, principal: Principal, digest: str) -> None:
    """맞으면 `jti` 를 쓴 것으로 남긴다. 틀리면 `ConfirmRejected`(기록은 `record_rejection`)."""
    reason = _check(token, tool, principal, digest)
    if reason is not None:
        raise ConfirmRejected(reason)


def purge_used() -> int:
    """만료가 지난 사용 기록을 지운다 — 그 `jti` 는 어차피 `expired` 로 거부된다. 지운 수."""
    from sandcorp_kit.mcp.models import UsedConfirmToken

    deleted, _ = UsedConfirmToken.objects.filter(expires_at__lt=now()).delete()
    return deleted


def record_rejection(tool: str, failure: ConfirmRejected) -> None:
    record_security("mcp.confirm", failure.reason, meta={"tool": tool})


def _check(token: str, tool: str, principal: Principal, digest: str) -> str | None:
    from sandcorp_kit.mcp.models import UsedConfirmToken

    if not _SHAPE.fullmatch(token):
        return "malformed"
    head, _, mac = token.partition(".")
    try:
        body, signature = _unb64(head), _unb64(mac)
    except (binascii.Error, ValueError):
        return "malformed"
    if not constant_time_compare(signature, _sign(body)):
        return "signature"
    claims = json.loads(body)
    if claims["tool"] != tool:
        return "tool"
    if claims["tenant"] != (principal.tenant_id or "") or claims["holder"] != _holder(principal):
        return "holder"
    if claims["args"] != digest:
        return "args"
    current = now()
    if current.timestamp() > claims["exp"]:
        return "expired"
    try:
        with transaction.atomic():
            UsedConfirmToken.objects.create(
                jti=claims["jti"],
                used_at=current,
                expires_at=datetime.fromtimestamp(claims["exp"], tz=current.tzinfo),
            )
    except IntegrityError:
        return "reused"
    return None
