"""Django 뷰가 받는 서명 주소(local·fake 어댑터) — HMAC-SHA256.

주소: `<prefix>o/<key>?m=<GET|PUT>&e=<만료 epoch>&ct=<형식>&n=<길이>&fn=<내려받을 이름>&s=<서명>`.
앞부분은 `kit-storage-object` 를 `kit_reverse` 로 만든다(마운트한 네임스페이스를 따른다).
서명은 (어댑터 계정 ID, 메서드, 키, 만료, 형식, 길이, 이름)을 덮는다 — 어느 하나라도
바꾸면 `verify` 가 거부한다. 비밀은 계정 옵션 `SIGNING_KEY`, 없으면 `SECRET_KEY` 에서 소금을 쳐
뽑는다(`salted_hmac`). 비밀·서명은 로그·오류 본문에 넣지 않는다.

주소는 상대 경로다. `STORAGE["PUBLIC_BASE_URL"]` 이 있으면 앞에 붙여 절대 주소로 낸다. 요청의
`Host` 머리에서 만들지 않는다. 기준 주소는 서명에 넣지 않는다 — 서버가 클라이언트가 쓴 origin 을
믿을 만하게 알 길이 없고, 호스트를 바꿔 써도 권한이 늘지 않는다.
"""

from __future__ import annotations

import hmac
import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from django.conf import settings
from django.utils.crypto import salted_hmac

from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.errors import KitConfigError, NotPermitted
from sandcorp_kit.core.reverse import kit_reverse
from sandcorp_kit.storage.backends import Method, PutLimits

SALT = "sandcorp_kit.storage.signing"
# https origin 만(host 와 port). userinfo·경로·쿼리·fragment 는 없다. 끝의 `/` 하나는 받아서 뗀다.
# 호스트 라벨은 1–63자 영문·숫자·`-`(앞뒤는 `-` 아님), 끝 `.`(FQDN)은 받는다. 포트는 앞 0 없이.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_ORIGIN = re.compile(
    rf"(https://(?:\[([0-9A-Fa-f:.]+)\]|{_LABEL}(?:\.{_LABEL})*\.?)(?::([1-9][0-9]{{0,4}}))?)/?"
)


def _origin(value: str) -> str | None:
    match = _ORIGIN.fullmatch(value)
    if match is None or int(match[3] or 0) > 65535:
        return None
    if match[2] is not None:
        try:
            ipaddress.IPv6Address(match[2])
        except ValueError:
            return None
    return match[1]


def public_base_url() -> str:
    """서명 주소 앞에 붙일 origin. 설정이 없거나 비었으면 `""`, 틀렸으면 `KitConfigError`."""
    conf = kit_settings().get("STORAGE", {})
    value = conf.get("PUBLIC_BASE_URL") if isinstance(conf, Mapping) else None
    if value is None or value == "":
        return ""
    origin = _origin(value) if isinstance(value, str) else None
    if origin is None:
        # 값은 싣지 않는다 — userinfo 에 비밀이 있을 수 있다
        raise KitConfigError(
            "STORAGE.PUBLIC_BASE_URL 은 https origin 이어야 한다 — 경로·쿼리·fragment·계정 없이"
        )
    return origin


class BadSignature(NotPermitted):
    """서명이 틀렸거나 만료됐다(403). 어느 쪽인지 말하지 않는다."""

    code = "bad_signature"
    status = 403
    security = True


def _bad() -> BadSignature:
    return BadSignature("서명 주소가 맞지 않거나 만료됐다")


@dataclass(frozen=True, slots=True)
class Signed:
    account: str
    method: Method
    key: str
    expires_at: int
    content_type: str = ""
    length: int = 0
    filename: str = ""


def _secret(signing_key: str) -> str:
    return signing_key or str(settings.SECRET_KEY)


def _mac(signing_key: str, signed: Signed) -> str:
    text = "\n".join(
        (
            signed.account,
            signed.method,
            signed.key,
            str(signed.expires_at),
            signed.content_type,
            str(signed.length),
            signed.filename,
        )
    )
    return salted_hmac(SALT, text, secret=_secret(signing_key), algorithm="sha256").hexdigest()


def sign(
    signing_key: str,
    account: str,
    key: str,
    method: Method,
    expires: int,
    filename: str | None,
    limits: PutLimits | None,
) -> str:
    signed = Signed(
        account,
        method,
        key,
        int(now().timestamp()) + expires,
        "" if limits is None else limits.content_type,
        0 if limits is None else limits.length,
        filename or "",
    )
    query = {"m": method, "e": str(signed.expires_at), "s": _mac(signing_key, signed)}
    if limits is not None:
        query |= {"ct": limits.content_type, "n": str(limits.length)}
    if filename:
        query["fn"] = filename
    base = kit_reverse("kit-storage-object", kwargs={"key": key})
    return f"{public_base_url()}{quote(base, safe='/')}?{urlencode(query)}"


def verify(signing_key: str, account: str, key: str, query: dict[str, str]) -> Signed:
    """주소의 쿼리를 검사해 서명 내용을 돌려준다. 틀리거나 만료면 `BadSignature`."""
    try:
        method = query["m"]
        expires_at = int(query["e"])
        length = int(query.get("n", "0"))
    except (KeyError, ValueError):
        raise _bad() from None
    if method not in ("GET", "PUT"):
        raise _bad()
    signed = Signed(
        account,
        "GET" if method == "GET" else "PUT",
        key,
        expires_at,
        query.get("ct", ""),
        length,
        query.get("fn", ""),
    )
    if not hmac.compare_digest(_mac(signing_key, signed), query.get("s", "")):
        raise _bad()
    if now().timestamp() >= expires_at:
        raise _bad()
    return signed
