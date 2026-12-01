"""`FakeNetwork` — 해석기·연결기·단조 시계를 함께 바꾸는 시험 네트워크(실네트워크 없음).

    net = FakeNetwork({"api.example": ["93.184.215.14"]})
    net.reply("https://api.example/v1/x", json={"ok": True})
    t = net.configured("svc", origins=["https://api.example"], limits=Limits.API)
    t.fetch("https://api.example/v1/x")
    assert [r.target for r in net.calls] == ["/v1/x"]

응답 고정본은 (IP, 이름, 경로)마다다. `route(url, handler)` 는 고정본 대신 요청(`Request`)을 받아
`FakeReply` 를 만드는 함수를 건다(가짜 제공자처럼 요청 본문을 보고 답하는 서버). `fail` 로 단계별
실패(`connect`·`tls`·`send`·`headers`·`body` — `body` 는 응답 머리 뒤 끊김), `seconds` 로
느린 흘림(가짜 시계를 그만큼 민다), 큰 `body` 로 크기 초과,
`headers={"Content-Encoding": "gzip"}` 로 압축을 흉내 낸다.
"""

from __future__ import annotations

import ipaddress
import json as jsonlib
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from sandcorp_kit.core.outbound.errors import OutboundFailed, Stage, effect_of
from sandcorp_kit.core.outbound.transport import Credential, Target, Transmitter, configured, public
from sandcorp_kit.core.outbound.wire import Limits, Network, RawReply, Request, ResolverPool


@dataclass(frozen=True, slots=True)
class FakeReply:
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""
    seconds: float = 0.0
    fail: Stage | None = None
    reason: str = "reset"


type Handler = Callable[[Request], FakeReply]
"""요청 하나 → 응답 고정본. `fail` 을 단 `FakeReply` 로 단계별 실패도 낸다."""


class FakeNetwork:
    """`dns`: 이름 → 주소들(None 이면 해석 실패). 같은 이름에 `answers()` 로 차례 답(재결속)."""

    def __init__(
        self,
        dns: Mapping[str, Sequence[str] | None] | None = None,
        *,
        pool: ResolverPool | None = None,
    ) -> None:
        self._dns: dict[str, list[Sequence[str] | None]] = {
            host: [answer] for host, answer in (dns or {}).items()
        }
        self._replies: dict[tuple[str, str, str], FakeReply | Handler] = {}
        self.calls: list[Request] = []
        self.resolved: list[str] = []
        self.clock = 0.0
        self.pool = pool or ResolverPool(4, 16)

    # --- 고정본 ---
    def answers(self, host: str, *answers: Sequence[str] | None) -> None:
        """해석할 때마다 차례로 낸다(마지막 답은 계속)."""
        self._dns[host] = list(answers)

    def add_host(self, host: str, addresses: Sequence[str]) -> None:
        """이름이 아직 없을 때만 주소를 둔다(시험이 먼저 정한 `dns` 를 덮지 않는다)."""
        self._dns.setdefault(host, [list(addresses)])

    def reply(
        self,
        url: str,
        *,
        ip: str | None = None,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
        json: object = None,
        seconds: float = 0.0,
        fail: Stage | None = None,
        reason: str = "reset",
    ) -> None:
        merged = dict(headers or {})
        if json is not None:
            body = jsonlib.dumps(json).encode()
            merged.setdefault("Content-Type", "application/json")
        self._replies[self._key(url, ip)] = FakeReply(status, merged, body, seconds, fail, reason)

    def route(self, url: str, handler: Handler, *, ip: str | None = None) -> None:
        """그 주소의 요청을 `handler` 가 받아 답한다(같은 열쇠의 `reply` 를 바꾼다)."""
        self._replies[self._key(url, ip)] = handler

    def _key(self, url: str, ip: str | None) -> tuple[str, str, str]:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if ip is None:
            answer = self._dns.get(host, [None])[0]
            ip = answer[0] if answer else host
        return (_ip_key(ip), host, parts.path or "/")

    # --- 이음매 ---
    def resolve(self, host: str, port: int) -> Sequence[str]:
        self.resolved.append(host)
        queue = self._dns.get(host)
        if not queue:
            raise OSError(f"해석 실패: {host}")
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if answer is None:
            raise OSError(f"해석 실패: {host}")
        return list(answer)

    def connect(self, request: Request) -> RawReply:
        path = request.target.split("?", 1)[0]
        found = self._replies.get((_ip_key(request.ip), request.host, path))
        if found is None:
            raise OutboundFailed("connect", "none", "refused")
        if not isinstance(found, FakeReply):
            found = found(request)
        if found.fail in ("connect", "tls"):
            raise OutboundFailed(found.fail, "none", found.reason)
        self.calls.append(request)  # 요청 바이트가 나갔다
        if found.fail in ("send", "headers"):
            raise OutboundFailed(found.fail, effect_of(found.fail), found.reason)
        self.clock += found.seconds
        if self.clock > request.deadline:
            raise OutboundFailed("body", "possible", "timeout")
        if found.fail == "body":  # 응답 머리 뒤 끊김
            raise OutboundFailed("body", "possible", found.reason)
        if len(found.body) > request.max_bytes:
            raise OutboundFailed("body", "possible", "too_large")
        headers = {name.lower(): value for name, value in found.headers.items()}
        return RawReply(found.status, headers, found.body)

    def monotonic(self) -> float:
        return self.clock

    # --- 받은 것 ---
    @property
    def connections(self) -> list[str]:
        """요청 바이트를 받은 IP 들(연결 0 확인용)."""
        return [call.ip for call in self.calls]

    def headers_of(self, index: int) -> dict[str, str]:
        return {name.lower(): value for name, value in self.calls[index].headers}

    # --- 전송기 ---
    @property
    def network(self) -> Network:
        return Network(
            resolver=self.resolve,
            connector=self.connect,
            monotonic=self.monotonic,
            pool=self.pool,
        )

    def public(self, limits: Limits = Limits.METADATA) -> Transmitter:
        return public(limits, network=self.network)

    def configured(
        self,
        name: str,
        *,
        origins: Iterable[str],
        limits: Limits = Limits.API,
        credentials: Iterable[Credential] = (),
        bearer_to: Iterable[Target] = (),
    ) -> Transmitter:
        return configured(
            name,
            origins=origins,
            limits=limits,
            credentials=credentials,
            bearer_to=bearer_to,
            network=self.network,
        )


def _ip_key(text: str) -> str:
    """IP 표기를 맞춘다 — IPv4 매핑 IPv6 의 `str` 이 판마다 다르다(3.12 `::ffff:808:808`)."""
    try:
        return ipaddress.ip_address(text).exploded
    except ValueError:
        return text
