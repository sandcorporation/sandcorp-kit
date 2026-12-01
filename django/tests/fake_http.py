"""관문 `FakeNetwork` 위 가짜 HTTP 서버 — 받은 요청을 쌓고 정한 답을 차례로 돌려준다.

    http = FakeHttp([Answer(200, b"{}"), "body"])     # 둘째 요청은 응답 머리 뒤 끊김
    http.serve("https://api.example/v1/x")
    t = SomeAdapter.transmitter(options, network=http.network)

답이 `Stage` 문자열이면 그 단계에서 끊긴다(`connect`·`tls` 는 요청 바이트 0 — 요청을 쌓지 않는다).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from sandcorp_kit.core.outbound import Network
from sandcorp_kit.core.outbound.errors import Stage
from sandcorp_kit.core.outbound.testing import FakeNetwork, FakeReply
from sandcorp_kit.core.outbound.wire import Request

PUBLIC_IP = "93.184.215.14"


@dataclass(frozen=True, slots=True)
class Answer:
    status: int
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)


type Step = Answer | Stage


@dataclass(frozen=True, slots=True)
class Seen:
    method: str
    url: str
    headers: dict[str, str]
    body: bytes


class FakeHttp:
    def __init__(
        self, answers: Sequence[Step] = (), *, dns: Mapping[str, Sequence[str]] | None = None
    ) -> None:
        self.answers = list(answers)
        self.requests: list[Seen] = []
        self.net = FakeNetwork(dns)

    def serve(self, *urls: str) -> FakeHttp:
        for url in urls:
            host = url.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
            self.net.add_host(host, [PUBLIC_IP])
            self.net.route(url, self._answer)
        return self

    @property
    def network(self) -> Network:
        return self.net.network

    def _answer(self, request: Request) -> FakeReply:
        step = self.answers.pop(0)
        if step in ("connect", "tls"):
            return FakeReply(fail=step)
        default = {"https": 443, "http": 80}[request.scheme]
        port = "" if request.port == default else f":{request.port}"
        self.requests.append(
            Seen(
                request.method,
                f"{request.scheme}://{request.host}{port}{request.target}",
                dict(request.headers),
                request.body,
            )
        )
        if isinstance(step, Answer):
            return FakeReply(step.status, step.headers, step.body)
        return FakeReply(fail=step)
