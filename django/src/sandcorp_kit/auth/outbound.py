"""바깥 HTTP 호출(소셜 제공자 토큰·프로필, JWKS) — spec/modules/auth.md 「바깥 호출」.

전송은 갈아 끼울 수 있는 함수 하나(`Transport`)다. 기본은 표준 라이브러리 `urllib`(리다이렉트를
따라가지 않는다). 설정 `SANDCORP_KIT["AUTH"]["HTTP_TRANSPORT"]` 에 경로를 주거나, 시험은
`use_transport(fake)` 로 바꾼다 — 시험은 실네트워크를 쓰지 않는다.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal, cast

from django.utils.module_loading import import_string

from sandcorp_kit.auth.conf import auth_section

TIMEOUT_SECONDS = 5.0
MAX_BYTES = 64 * 1024


class OutboundFailed(Exception):
    """바깥 호출이 쓸 수 있는 응답을 주지 않았다. 메시지는 서버 로그용(토큰을 담지 않는다)."""


@dataclass(frozen=True, slots=True)
class Outbound:
    method: Literal["GET", "POST"]
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    form: Mapping[str, str] | None = None
    timeout: float = TIMEOUT_SECONDS
    max_bytes: int = MAX_BYTES

    @property
    def body(self) -> bytes | None:
        return None if self.form is None else urllib.parse.urlencode(self.form).encode()


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: bytes


type Transport = Callable[[Outbound], Reply]
"""`Outbound` 를 보낸다. 네트워크 실패는 `OSError`, HTTP 상태는 무엇이든 `Reply`."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # 리다이렉트는 실패로 본다


_opener = urllib.request.build_opener(_NoRedirects)


def urllib_transport(call: Outbound) -> Reply:
    request = urllib.request.Request(
        call.url, data=call.body, method=call.method, headers=dict(call.headers)
    )
    try:
        with _opener.open(request, timeout=call.timeout) as response:
            return Reply(response.status, response.read(call.max_bytes + 1))
    except urllib.error.HTTPError as error:
        with error:
            return Reply(error.code, error.read(call.max_bytes + 1))


_overrides: list[Transport] = []


def transport() -> Transport:
    if _overrides:
        return _overrides[-1]
    path = auth_section().get("HTTP_TRANSPORT")
    if path:
        return cast(Transport, import_string(str(path)))
    return urllib_transport


@contextmanager
def use_transport(value: Transport) -> Iterator[Transport]:
    _overrides.append(value)
    try:
        yield value
    finally:
        _overrides.remove(value)


def send(call: Outbound) -> Reply:
    try:
        reply = transport()(call)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise OutboundFailed(
            f"{call.method} {_origin(call.url)} 실패: {type(error).__name__}"
        ) from error
    if len(reply.body) > call.max_bytes:
        raise OutboundFailed(f"{_origin(call.url)} 응답이 너무 크다")
    return reply


def send_json(call: Outbound) -> dict[str, object]:
    """200 과 JSON 객체만 받는다."""
    reply = send(call)
    if reply.status != 200:
        raise OutboundFailed(f"{_origin(call.url)} 상태 {reply.status}")
    try:
        payload: object = json.loads(reply.body)
    except ValueError as error:
        raise OutboundFailed(f"{_origin(call.url)} 응답이 JSON 이 아니다") from error
    if not isinstance(payload, dict):
        raise OutboundFailed(f"{_origin(call.url)} 응답이 객체가 아니다")
    return payload


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"
