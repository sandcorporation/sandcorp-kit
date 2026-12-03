"""CIMD(OAuth Client ID Metadata Document) — spec/modules/auth.md 「CIMD」.

`client_id` 가 https 주소인 공개 클라이언트(claude.ai MCP 커넥터 등)는 등록 없이
그 주소의 메타데이터 문서로 정해진다. 문서는 관문 `core.outbound.public`(`Limits.METADATA`)
으로만 받는다:

- https·443·허용 계열 주소만(허용 목록 출처 예외), 사용자 정보(`user@`) 없는 주소만.
- 이름을 한 번 해석해 그 IP 로 연결(DNS 재결속 방지). 해석한 주소 중 하나라도 허용 계열이
  아니면 거부(spec/modules/core.md 「안전한 외부 HTTP」).
- 리다이렉트는 자동으로 따르지 않고 홉마다 같은 검사를 다시(최대 3단계).
- 연결 3초·전체 5초, 본문 64KB, 압축 응답 거부, `Content-Type: application/json` 만.
- 문서의 `client_id` 는 주소와 정확히 같아야 한다. 캐시는 `Cache-Control: max-age`(최대 24시간).
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from sandcorp_kit.audit.security import record_security
from sandcorp_kit.auth.conf import auth_settings
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.tokens import cimd_scope_names
from sandcorp_kit.core import outbound
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.outbound import Limits, OutboundFailed, OutboundRefused, Reply, Transmitter
from sandcorp_kit.core.override import Override

MAX_REDIRECTS = Limits.METADATA.redirects
CONNECT_TIMEOUT = Limits.METADATA.connect
TOTAL_TIMEOUT = Limits.METADATA.total
MAX_BYTES = Limits.METADATA.max_bytes
MAX_CACHE_SECONDS = 24 * 3600


class CimdRejected(Exception):
    """메타데이터 문서를 받지 않았다. `reason` 은 보안 기록용 짧은 이름."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Fetched:
    document: dict[str, object]
    max_age: int


# 관문 거부·실패 사유 → 지금 보안 기록 사유
# (호환 벡터 auth/cimd-fetch.json·core/compat/outbound/cimd.json).
_REASONS = {
    "scheme": "url",
    "host": "url",
    "userinfo": "url",
    "port": "url",
    "dns": "dns",
    "private_address": "address",
    "timeout": "timeout",
    "saturated": "timeout",
    "too_large": "too_large",
    "encoding": "encoding",
}


def _reason(error: OutboundRefused | OutboundFailed) -> str:
    return _REASONS.get(error.reason, "connect")


@dataclass(frozen=True, slots=True)
class SafeFetcher:
    """관문 `public` 전송기(`Limits.METADATA`)로 문서를 받는다 — 관문의 원형이 여기서 옮겨 갔다."""

    transmitter: Transmitter | None = None

    def __call__(self, url: str) -> Fetched:
        sender = self.transmitter or outbound.public(Limits.METADATA)
        try:
            reply = sender.fetch(url, headers={"Accept": "application/json"})
        except (OutboundRefused, OutboundFailed) as error:
            raise CimdRejected(_reason(error)) from error
        return _document(reply)


_MAX_AGE = re.compile(r"max-age\s*=\s*(\d+)")


def _document(reply: Reply) -> Fetched:
    if reply.status in outbound.transport.REDIRECTS and "location" in reply.headers:
        raise CimdRejected("redirects")  # 리다이렉트 3번을 넘었다
    if reply.status != 200:
        raise CimdRejected("status")
    content_type = reply.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise CimdRejected("content_type")
    if len(reply.body) > MAX_BYTES:
        raise CimdRejected("too_large")
    try:
        document: object = json.loads(reply.body)
    except ValueError as error:
        raise CimdRejected("json") from error
    if not isinstance(document, dict):
        raise CimdRejected("json")
    cache = reply.headers.get("cache-control", "").lower()
    found = _MAX_AGE.search(cache)
    max_age = 0 if "no-store" in cache or found is None else int(found.group(1))
    return Fetched(cast(dict[str, object], document), min(max_age, MAX_CACHE_SECONDS))


type Fetcher = Callable[[str], Fetched]
_fetcher: Override[Fetcher] = Override()


def fetcher() -> Fetcher:
    value = _fetcher.current()
    return value if value is not None else SafeFetcher()


def use_fetcher(value: Fetcher) -> AbstractContextManager[Fetcher]:
    """시험이 가짜 해석기·연결기를 꽂은 fetcher 로 바꾼다(실네트워크 없음)."""
    return _fetcher.use(value)


def enabled() -> bool:
    return bool(auth_settings().cimd)


def allowed(url: str) -> bool:
    """`CIMD_ALLOW`(주소 목록)가 있으면 그 주소만 — 목록 밖은 조회하지 않는다(공개 데모 K33)."""
    allow = auth_settings().cimd_allow
    return allow is None or url in cast(Sequence[str], allow)


def is_metadata_url(client_id: str) -> bool:
    return client_id.startswith("https://")


def _strings(value: object) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return cast(list[str], value)


@dataclass(frozen=True, slots=True)
class Metadata:
    name: str
    redirect_uris: list[str]
    max_age: int


def fetch_metadata(url: str) -> Metadata:
    """주소의 문서를 받아 검사한다. 거부는 `CimdRejected(reason)`."""
    fetched = fetcher()(url)
    document = fetched.document
    if document.get("client_id") != url:
        raise CimdRejected("client_id")
    redirect_uris = _strings(document.get("redirect_uris"))
    if not redirect_uris or any(
        urllib.parse.urlsplit(uri).scheme != "https" for uri in redirect_uris
    ):
        raise CimdRejected("redirect_uris")
    if document.get("token_endpoint_auth_method", "none") != "none":
        raise CimdRejected("auth_method")
    name = document.get("client_name")
    return Metadata((name if isinstance(name, str) else url)[:255], redirect_uris, fetched.max_age)


def _room_for_new_client(at: datetime) -> bool:
    """CIMD 행이 상한에 닿았으면 지운 뒤 다시 센다.

    지우는 행: 문서 캐시가 지났고 아무도 쓰지 않은 행(동의·리프레시 패밀리·인가 코드 없음).
    """
    limit = int(cast(int, auth_settings().cimd_max_clients))
    cimd_rows = OAuthClient.objects.exclude(metadata_url="")
    if cimd_rows.count() < limit:
        return True
    from sandcorp_kit.auth.models import AuthorizationCode, Consent
    from sandcorp_kit.core import state

    cimd_rows.filter(metadata_expires_at__lte=at).exclude(
        pk__in=Consent.objects.values("client_id")
    ).exclude(pk__in=state.refresh_store().client_pks_with_families()).exclude(
        pk__in=AuthorizationCode.objects.values("client_id")
    ).delete()
    return cimd_rows.count() < limit


def client_from_metadata(url: str) -> OAuthClient | None:
    """주소의 메타데이터 문서로 정한 공개 클라이언트. CIMD 가 꺼졌거나 문서를 못 받으면 None."""
    if not enabled() or len(url) > 512:
        return None
    if not allowed(url):
        record_security("auth.cimd.rejected", "not_allowed", meta={"client_id": url})
        return None
    row = OAuthClient.objects.filter(client_id=url).first()
    if row is not None and not row.active:
        return None
    at = now()
    scopes = cimd_scope_names(auth_settings().cimd_scopes)
    if row is not None and row.metadata_expires_at is not None and row.metadata_expires_at > at:
        if row.allowed_scopes != scopes:  # 문서 캐시 동안에도 허용 목록은 지금 설정을 따른다
            row.allowed_scopes = scopes
            row.save(update_fields=["allowed_scopes"])
        return row
    try:
        metadata = fetch_metadata(url)
    except CimdRejected as error:
        record_security("auth.cimd.rejected", error.reason, meta={"client_id": url})
        return None
    fields = {
        "name": metadata.name,
        "type": OAuthClient.Type.PUBLIC,
        "secret_hash": "",
        "redirect_uris": metadata.redirect_uris,
        "metadata_url": url,
        "metadata_expires_at": at + timedelta(seconds=metadata.max_age),
        "allowed_scopes": scopes,
    }
    if row is None:
        if not _room_for_new_client(at):
            record_security("auth.cimd.rejected", "capacity", meta={"client_id": url})
            return None
        return OAuthClient.objects.create(client_id=url, created_at=at, **fields)
    for name_, value in fields.items():
        setattr(row, name_, value)
    row.save()
    return row
