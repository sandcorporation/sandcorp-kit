"""솔라피 어댑터 — SMS·LMS·알림톡(spec/modules/notify.md 「솔라피」, 명세 D4).

계정 옵션은 `SANDCORP_KIT["ADAPTERS"]["notify.channel"]["solapi"][<별칭>]["OPTIONS"]` =
`{"API_KEY", "API_SECRET", "PF_ID", "SENDER", "BASE_URL"}`(발신번호 `SENDER` 포함 — 설정을 스스로
읽지 않는다). 인스턴스는 Slot `notify.channel` 경계만 만든다. 호출은 관문(`core.outbound`)
`configured` 전송기로만 한다 — 생성자 `(options, *, account, transport=None)`, `transport` 가 없으면
계정 옵션으로 만든다(출처는 `BASE_URL` 하나, HMAC 서명은 `Signer` 가 발송·조회 요청에만 보낼
때마다). 시험은 `SolapiChannel(options, account=…, transport=SolapiChannel.transmitter(options,
network=…))` 에 `FakeNetwork` 로 문서 예시 고정본을 건다(실계정 녹화는 L02).

- 알림톡은 `kakaoOptions.disableSms=true` — 대행사 자체 대체 발송을 끄고 키트가 대체한다.
- 대행사 예약 발송은 쓰지 않는다(키트 Outbox `due_at`).
- 사용자 정의 값(`customFields`)으로는 목록을 거를 수 없어 멱등 키 재조회가 안 된다
  (능력 `lookup` 없음). 보낸 뒤 응답을 잃은 발송(관문 `effect=possible`)은 `NeedsHuman` → unknown,
  요청 전 실패(`effect=none`)는 `Transient`(재시도), 관문 거부(사설 주소·http·설정 밖 출처)는
  설정 오류(`KitConfigError` — 재시도로 고쳐지지 않는다).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.parse
from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar, cast

from sandcorp_kit.core import ids
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.effects import guard_effect
from sandcorp_kit.core.errors import KitConfigError, NeedsHuman, Rejected, Transient
from sandcorp_kit.core.ext import AccountRef, Adapter, Health, HealthStatus, status_health
from sandcorp_kit.core.outbound import (
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    Reply,
    Signer,
    Target,
    Transmitter,
    configured,
    parse,
)
from sandcorp_kit.notify.channels import (
    TRACKS_DELIVERY,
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


DEFAULT_BASE = "https://api.solapi.com"
SEND_PATH = "/messages/v4/send-many/detail"
LIST_PATH = "/messages/v4/list"


def auth_header(api_key: str, api_secret: str, date: str, salt: str) -> str:
    """`HMAC-SHA256 apiKey=…, date=…, salt=…, signature=hex(HMAC(secret, date+salt))`."""
    signature = hmac.new(api_secret.encode(), (date + salt).encode(), hashlib.sha256).hexdigest()
    return f"HMAC-SHA256 apiKey={api_key}, date={date}, salt={salt}, signature={signature}"


def message_body(message: Message, *, sender: str, pf_id: str = "") -> JSONObject:
    """`POST /messages/v4/send-many/detail` 의 메시지 하나 — `sender` 는 계정 `OPTIONS.SENDER`."""
    item: JSONObject = {"to": address(message), "from": sender, "text": message.body}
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


class SolapiChannel(Adapter):
    name: ClassVar[str] = "solapi"
    fake: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[str]] = frozenset({TRACKS_DELIVERY})
    required_options: ClassVar[frozenset[str]] = frozenset({"API_KEY", "API_SECRET", "SENDER"})

    def __init__(
        self,
        options: Mapping[str, object],
        *,
        account: AccountRef,
        transport: Transmitter | None = None,
    ) -> None:
        super().__init__(options, account=account)
        self.transport = transport
        self.health_transport: Transmitter | None = None  # 시험이 가짜 네트워크 전송기를 건다

    @staticmethod
    def transmitter(
        options: Mapping[str, object], *, network: Network | None = None
    ) -> Transmitter:
        """계정 옵션으로 만든 전송기 — `API` 한도, 서명은 발송(POST)·조회(GET) 요청에만."""
        base = str(options.get("BASE_URL") or DEFAULT_BASE).rstrip("/")
        send, listing = parse(base + SEND_PATH), parse(base + LIST_PATH)
        key, secret = str(options.get("API_KEY", "")), str(options.get("API_SECRET", ""))

        def sign(method: str, path: str, body: bytes) -> Mapping[str, str]:
            date = now().strftime("%Y-%m-%dT%H:%M:%SZ")
            return {"Authorization": auth_header(key, secret, date, ids.token_hex(16))}

        targets = {
            Target(send.origin, "POST", send.path),
            Target(listing.origin, "GET", listing.path),
        }
        return configured(
            "notify.solapi",
            origins=[send.origin],
            limits=Limits.API,
            credentials=[Signer(sign, to=targets)],
            network=network,
        )

    @staticmethod
    def health_transmitter(
        options: Mapping[str, object], *, network: Network | None = None
    ) -> Transmitter:
        """health 전용 — `HEALTH` 한도(3초), 서명은 메시지 목록 GET 에만."""
        base = str(options.get("BASE_URL") or DEFAULT_BASE).rstrip("/")
        listing = parse(base + LIST_PATH)
        key, secret = str(options.get("API_KEY", "")), str(options.get("API_SECRET", ""))

        def sign(method: str, path: str, body: bytes) -> Mapping[str, str]:
            date = now().strftime("%Y-%m-%dT%H:%M:%SZ")
            return {"Authorization": auth_header(key, secret, date, ids.token_hex(16))}

        return configured(
            "notify.solapi/health",
            origins=[listing.origin],
            limits=Limits.HEALTH,
            credentials=[Signer(sign, to=Target(listing.origin, "GET", listing.path))],
            network=network,
        )

    def health(self) -> Health:
        """메시지 목록 GET 하나(`limit=1` — 상태 조회와 같은 읽기 끝점, 발송·과금 없음).

        2xx `ok`, 429 `degraded`, 그 밖·실패 `down`. 본문은 읽지 않는다."""
        url = (self.option("BASE_URL") or DEFAULT_BASE).rstrip("/") + LIST_PATH + "?limit=1"
        try:
            sender = self.health_transport or self.health_transmitter(self.options)
            answer = sender.fetch(url)
        except OutboundRefused as error:
            return Health(HealthStatus.DOWN, f"관문 거부: {error.reason}")
        except OutboundFailed as error:
            return Health(HealthStatus.DOWN, f"{error.stage}/{error.reason}")
        return status_health(answer.status)

    def _call(self, method: str, path: str, body: JSONObject | None = None) -> Reply:
        """관문 거부는 설정 오류로 — 사설 주소·http·설정 밖 출처는 `OUTBOUND.ALLOW`·`BASE_URL`
        로 고친다."""
        url = (self.option("BASE_URL") or DEFAULT_BASE).rstrip("/") + path
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers = {} if data is None else {"Content-Type": "application/json"}
        try:
            if self.transport is None:
                self.transport = self.transmitter(self.options)
            return self.transport.fetch(url, method=method, headers=headers, body=data)
        except OutboundRefused as error:
            raise KitConfigError(f"솔라피 호출을 관문이 거부했다: {error.reason}") from error

    def send(self, message: Message) -> SendResult:
        guard_effect("채널 send")
        payload: JSONObject = {
            "messages": [
                message_body(message, sender=self.option("SENDER"), pf_id=self.option("PF_ID"))
            ]
        }
        try:
            response = self._call("POST", SEND_PATH, payload)
        except OutboundFailed as error:
            if error.effect == "none":  # 요청 바이트를 쓰기 전 — 다시 보내도 된다
                raise Transient(f"연결 실패: {error.stage}/{error.reason}") from error
            raise NeedsHuman(f"응답 없음: {error.stage}/{error.reason}") from error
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
            response = self._call("GET", f"{LIST_PATH}?{query}")
        except OutboundFailed as error:  # 읽기 — 그 조회만 실패, 메시지 상태는 그대로
            raise Transient(f"{error.stage}/{error.reason}") from error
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
