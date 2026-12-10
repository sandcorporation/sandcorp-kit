"""Slack v0 서명 검사(spec/modules/slack.md 「받기」 1, 벡터 `spec/vectors/slack/signature.json`).

`v0=hex(HMAC-SHA256(SIGNING_SECRET, "v0:<ts>:<원본 본문>"))` 을 상수 시간으로 비교한다.
본문은 파싱하기 전의 원본 바이트다. 머리가 없거나 모양이 틀리면 400, 5분 창 밖이면 401
`signature_expired`, 다르면 401 `invalid_signature`. 실패는 모두 보안 기록 `slack.signature`
(이유만 — 서명·본문·비밀은 싣지 않는다).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, Unauthenticated
from sandcorp_kit.slack import conf

ACTION = "slack.signature"
TIMESTAMP_HEADER = "X-Slack-Request-Timestamp"
SIGNATURE_HEADER = "X-Slack-Signature"
VERSION = "v0"

_TIMESTAMP = re.compile(r"\d{1,12}")
_SIGNATURE = re.compile(r"v0=[0-9a-f]{64}")


def sign(secret: str, timestamp: str, body: bytes) -> str:
    """서명 값(`v0=…`). 시험·벡터가 같은 식으로 만든다."""
    base = f"{VERSION}:{timestamp}:".encode() + body
    return f"{VERSION}=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def _refuse(reason: str) -> None:
    # 서명이 맞기 전에는 테넌트를 믿지 않는다 — 위조된 `X-Tenant` 의 테넌트에 기록을 쌓지 않는다.
    record_security(ACTION, reason, global_row=True)


def verify(headers: Mapping[str, str], body: bytes) -> None:
    """서명이 맞고 5분 창 안이면 돌아온다. 아니면 위 오류를 올린다."""
    timestamp = headers.get(TIMESTAMP_HEADER, "")
    signature = headers.get(SIGNATURE_HEADER, "")
    if not timestamp or not signature:
        _refuse("missing_header")
        raise InvalidArgs("서명 머리가 없다")
    if not _TIMESTAMP.fullmatch(timestamp) or not _SIGNATURE.fullmatch(signature):
        _refuse("malformed_header")
        raise InvalidArgs("서명 머리 모양이 틀렸다")
    if abs(int(now().timestamp()) - int(timestamp)) > conf.SIGNATURE_WINDOW_SECONDS:
        _refuse("expired")
        raise Unauthenticated("요청 시각이 창 밖이다", code="signature_expired")
    expected = sign(conf.signing_secret(), timestamp, body)
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        _refuse("invalid")
        raise Unauthenticated("서명이 맞지 않는다", code="invalid_signature")
