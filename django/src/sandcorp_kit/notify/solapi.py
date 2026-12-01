"""솔라피 어댑터 — SMS·LMS·알림톡(spec/modules/notify.md 「솔라피」, 명세 D4).

설정 `SANDCORP_KIT["NOTIFY"]["SOLAPI"] = {"API_KEY", "API_SECRET", "PF_ID", "BASE_URL"}`,
발신번호는 `NOTIFY["SENDER"]`. 시험은 `SolapiChannel(transport=…)` 에 문서 예시 고정본을
돌려주는 가짜 HTTP 를 넣는다(실계정 녹화는 L02).

- 알림톡은 `kakaoOptions.disableSms=true` — 대행사 자체 대체 발송을 끄고 키트가 대체한다.
- 대행사 예약 발송은 쓰지 않는다(키트 Outbox `due_at`).
- 사용자 정의 값(`customFields`)으로는 목록을 거를 수 없어 멱등 키 재조회가 안 된다
  (`can_lookup=False`). 응답 없이 끊긴 요청은 `NeedsHuman` → unknown.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Protocol, cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import NeedsHuman, Rejected, Transient
from sandcorp_kit.notify.channels import (
    Delivery,
    SendResult,
    address,
)

if TYPE_CHECKING:
    from sandcorp_kit.notify.models import Message

JSONObject = dict[str, object]

# 상태 코드(solapi.com/developers/api/msgstatus): 2000 정상 접수, 3000 이통사 접수(리포트 대기),
# 4000 수신 완료. 그 밖의 1xxx·2xxx·3xxx 는 실패.
PENDING_CODES = frozenset({"2000", "3000"})
DELIVERED_CODE = "4000"


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: bytes


class Transport(Protocol):
    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> HttpResponse:
        """응답을 돌려준다. 연결 전 실패는 `ConnectionError`, 응답 대기 중 끊김은 `TimeoutError`."""


def urllib_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> HttpResponse:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return HttpResponse(response.status, response.read())
    except urllib.error.HTTPError as error:
        return HttpResponse(error.code, error.read())
    except urllib.error.URLError as error:
        raise ConnectionError(str(error.reason)) from error


def solapi_settings() -> Mapping[str, str]:
    notify = cast(Mapping[str, object], kit_settings().get("NOTIFY", {}))
    return cast(Mapping[str, str], notify.get("SOLAPI", {}))


def sender() -> str:
    notify = cast(Mapping[str, object], kit_settings().get("NOTIFY", {}))
    return str(notify.get("SENDER", ""))


def auth_header(api_key: str, api_secret: str, date: str, salt: str) -> str:
    """`HMAC-SHA256 apiKey=…, date=…, salt=…, signature=hex(HMAC(secret, date+salt))`."""
    signature = hmac.new(api_secret.encode(), (date + salt).encode(), hashlib.sha256).hexdigest()
    return f"HMAC-SHA256 apiKey={api_key}, date={date}, salt={salt}, signature={signature}"


def message_body(message: Message, pf_id: str) -> JSONObject:
    """`POST /messages/v4/send-many/detail` 의 메시지 하나."""
    item: JSONObject = {"to": address(message), "from": sender(), "text": message.body}
    if message.channel == "alimtalk":
        item["type"] = "ATA"
        item["kakaoOptions"] = {
            "pfId": pf_id,
            "templateId": message.template.kakao_template_code,
            "variables": {f"#{{{k}}}": v for k, v in message.vars.items()},
            "disableSms": True,
        }
    elif message.channel == "lms":
        item["type"] = "LMS"
        if message.subject:
            item["subject"] = message.subject
    else:
        item["type"] = "SMS"
    return item


class SolapiChannel:
    can_lookup: ClassVar[bool] = False
    tracks_delivery: ClassVar[bool] = True

    def __init__(self, transport: Transport | None = None) -> None:
        self.transport: Transport = transport or urllib_transport

    def _call(self, method: str, path: str, body: JSONObject | None = None) -> HttpResponse:
        conf = solapi_settings()
        date = now().strftime("%Y-%m-%dT%H:%M:%SZ")
        headers = {
            "Authorization": auth_header(
                conf.get("API_KEY", ""), conf.get("API_SECRET", ""), date, ids.token_hex(16)
            ),
            "Content-Type": "application/json",
        }
        url = conf.get("BASE_URL", "https://api.solapi.com").rstrip("/") + path
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        return self.transport(method, url, headers, data)

    def send(self, message: Message) -> SendResult:
        guard_effect("채널 send")
        payload: JSONObject = {
            "messages": [message_body(message, solapi_settings().get("PF_ID", ""))]
        }
        try:
            response = self._call("POST", "/messages/v4/send-many/detail", payload)
        except ConnectionError as error:
            raise Transient(f"연결 실패: {error}") from error
        except TimeoutError as error:
            raise NeedsHuman(f"응답 없음: {error}") from error
        if response.status >= 500 or response.status == 429:
            raise Transient(f"HTTP {response.status}")
        if response.status >= 400:
            raise Rejected(f"HTTP {response.status}: {response.body[:200]!r}")
        data = cast(JSONObject, json.loads(response.body))
        failed = cast(list[JSONObject], data.get("failedMessageList") or [])
        if failed:
            first = failed[0]
            raise Rejected(f"{first.get('statusCode')}: {first.get('statusMessage')}")
        accepted = cast(list[JSONObject], data.get("messageList") or [])
        if not accepted:
            raise NeedsHuman("접수 목록이 비었다")
        return SendResult(str(accepted[0]["messageId"]))

    def lookup(self, idempotency_key: str) -> SendResult | None:
        raise NotImplementedError("솔라피는 멱등 키로 조회할 수 없다")

    def status(self, provider_id: str) -> Delivery:
        guard_effect("채널 status")
        query = urllib.parse.urlencode({"messageId": provider_id})
        try:
            response = self._call("GET", f"/messages/v4/list?{query}")
        except (ConnectionError, TimeoutError) as error:
            raise Transient(str(error)) from error
        if response.status != 200:
            raise Transient(f"HTTP {response.status}")
        data = cast(JSONObject, json.loads(response.body))
        # messageList 는 배열이 아니라 messageId 를 키로 하는 객체다.
        found = cast(Mapping[str, JSONObject], data.get("messageList") or {}).get(provider_id)
        if found is None:
            return Delivery.PENDING
        code = str(found.get("statusCode", ""))
        if code == DELIVERED_CODE:
            return Delivery.DELIVERED
        return Delivery.PENDING if code in PENDING_CODES else Delivery.FAILED


def webhook_signature(secret: str, t: str, body: bytes) -> str:
    """`v1` = HMAC-SHA256(key=hex(SHA1(secret)), msg="<t>.<원본 본문 바이트>")."""
    key = hashlib.sha1(secret.encode()).hexdigest().encode()
    return hmac.new(key, t.encode() + b"." + body, hashlib.sha256).hexdigest()


def parse_signature(header: str) -> tuple[str, str] | None:
    parts = dict(p.strip().split("=", 1) for p in header.split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    return (t, v1) if t and v1 else None


def well_formed(t: str, v1: str) -> bool:
    """`t` 는 ASCII 숫자만(`'²'` 같은 유니코드 숫자는 `int` 가 받거나 터진다), `v1` 은 ASCII 만
    (`compare_digest` 가 비 ASCII 글자에 TypeError)."""
    return t.isascii() and t.isdigit() and v1.isascii()
