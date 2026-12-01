"""전송 층 — 해석기·해석 풀·연결기·단조 마감·한도. 소켓·`http.client` 를 쓰는 키트의 유일한 자리.

이음매 둘: `Resolver`(이름 → 주소들)와 `Connector`(검사한 IP 로 연결해 요청 하나). 시험은
`core.outbound.testing.FakeNetwork` 가 둘을 함께 바꾼다.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from queue import SimpleQueue
from typing import TYPE_CHECKING, ClassVar, cast

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.outbound.errors import OutboundFailed, Stage, effect_of

if TYPE_CHECKING:
    from _typeshed import ReadableBuffer, WriteableBuffer


@dataclass(frozen=True, slots=True)
class Limits:
    """`connect`(연결 상한 초)·`total`(DNS 부터 본문 끝까지 단조 마감 초)·`max_bytes`(본문)·
    `redirects`(`public` 의 GET·HEAD 만 따르는 수)."""

    connect: float
    total: float
    max_bytes: int
    redirects: int = 0

    METADATA: ClassVar[Limits]
    API: ClassVar[Limits]
    LLM: ClassVar[Limits]
    HEALTH: ClassVar[Limits]


Limits.METADATA = Limits(3.0, 5.0, 64 * 1024, 3)
Limits.API = Limits(3.0, 30.0, 1024 * 1024, 0)
Limits.LLM = Limits(5.0, 120.0, 8 * 1024 * 1024, 0)
Limits.HEALTH = Limits(3.0, 3.0, 64 * 1024, 0)

type Resolver = Callable[[str, int], Sequence[str]]
"""(호스트, 포트) → IP 문자열들. 이름이 없으면 `OSError`."""


def system_resolver(host: str, port: int) -> Sequence[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


@dataclass(slots=True)
class _Job:
    resolver: Resolver
    host: str
    port: int
    future: Future[list[str]]


class ResolverPool:
    """프로세스 공유 해석 풀 — 동시 실행 `threads`, 대기 `queue`.

    마감에 끊긴 해석 스레드는 끝날 때까지 자리를 차지한다(파이썬 스레드는 죽일 수 없다) — 상한이
    곧 누수 상한이다. 자리가 없으면 기다리지 않고 `OutboundFailed(resolve, none, saturated)`.
    """

    def __init__(self, threads: int = 8, queue: int = 32) -> None:
        self.threads = threads
        self.queue = queue
        self._lock = threading.Lock()
        self._jobs: SimpleQueue[_Job] = SimpleQueue()
        self._pending = 0
        self._running = 0
        self._workers = 0

    @property
    def workers(self) -> int:
        """띄운 해석 스레드 수(상한 `threads`)."""
        return self._workers

    @property
    def running(self) -> int:
        return self._running

    def submit(self, resolver: Resolver, host: str, port: int) -> Future[list[str]]:
        future: Future[list[str]] = Future()
        with self._lock:
            if self._pending >= self.threads + self.queue:
                raise OutboundFailed("resolve", "none", "saturated")
            self._pending += 1
            start = self._workers < min(self.threads, self._pending)
            if start:
                self._workers += 1
        if start:
            threading.Thread(target=self._work, name="kit-outbound-dns", daemon=True).start()
        self._jobs.put(_Job(resolver, host, port, future))
        return future

    def _work(self) -> None:
        while True:
            job = self._jobs.get()
            with self._lock:
                self._running += 1
            try:
                job.future.set_result(list(job.resolver(job.host, job.port)))
            except BaseException as error:  # 부른 스레드에서 다시 던진다
                job.future.set_exception(error)
            finally:
                with self._lock:
                    self._running -= 1
                    self._pending -= 1


_shared: ResolverPool | None = None
_shared_lock = threading.Lock()


def shared_pool() -> ResolverPool:
    """`OUTBOUND.RESOLVER_THREADS`(기본 8)·`RESOLVER_QUEUE`(기본 32)로 처음 한 번 만든다."""
    global _shared
    with _shared_lock:
        if _shared is None:
            section = cast(Mapping[str, object], kit_settings().get("OUTBOUND", {}))
            _shared = ResolverPool(
                int(cast(int, section.get("RESOLVER_THREADS", 8))),
                int(cast(int, section.get("RESOLVER_QUEUE", 32))),
            )
        return _shared


def masked(headers: tuple[tuple[str, str], ...], body: bytes) -> str:
    """repr 용 — 머리는 이름만, 본문은 길이만(비밀 머리·폼 비밀 칸이 로그에 나가지 않게)."""
    names = ", ".join(f"{name}=***" for name, _ in headers)
    return f"headers=({names}), body=<{len(body)} bytes>"


@dataclass(frozen=True, slots=True, repr=False)
class Request:
    """연결기에 넘기는 요청 하나 — `ip` 로 연결하고 SNI·`Host`·인증서는 `host`."""

    ip: str
    scheme: str
    host: str
    port: int
    method: str
    target: str
    headers: tuple[tuple[str, str], ...]
    body: bytes
    connect_timeout: float
    deadline: float  # 단조 시계
    max_bytes: int

    def __repr__(self) -> str:
        return (
            f"Request({self.method} {self.scheme}://{self.host}:{self.port}{self.target} "
            f"via {self.ip}, {masked(self.headers, self.body)})"
        )


@dataclass(frozen=True, slots=True)
class RawReply:
    status: int
    headers: Mapping[str, str]  # 이름은 소문자
    body: bytes


type Connector = Callable[[Request], RawReply]
"""요청 하나를 보내고 응답을 받는다. 실패는 단계를 단 `OutboundFailed`. 리다이렉트는 안 따른다."""


class _DeadlineSocket(socket.socket):
    """받기·보내기마다 시간 한도를 남은 시간으로 줄인다(1바이트씩 흘려도 마감을 넘지 않는다)."""

    deadline: float = 0.0

    def _shrink(self) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("전체 시간 초과")
        self.settimeout(remaining)

    def recv_into(self, buffer: WriteableBuffer, nbytes: int = 0, flags: int = 0) -> int:
        self._shrink()
        return super().recv_into(buffer, nbytes, flags)

    def sendall(self, data: ReadableBuffer, flags: int = 0) -> None:
        self._shrink()
        super().sendall(data, flags)


class _DeadlineTLS(ssl.SSLSocket):
    deadline: float = 0.0

    def _shrink(self) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("전체 시간 초과")
        self.settimeout(remaining)

    def recv_into(self, buffer: WriteableBuffer, nbytes: int | None = None, flags: int = 0) -> int:
        self._shrink()
        return super().recv_into(buffer, nbytes, flags)

    def sendall(self, data: ReadableBuffer, flags: int = 0) -> None:
        self._shrink()
        super().sendall(data, flags)


class _Pinned(http.client.HTTPConnection):
    """이미 연(검사한 IP·TLS) 소켓을 쓰는 연결. 풀·keep-alive 없음."""

    def __init__(self, request: Request, sock: socket.socket) -> None:
        super().__init__(request.host, request.port, timeout=None)
        self.default_port = 443 if request.scheme == "https" else 80
        self.sock = sock

    def connect(self) -> None:  # 소켓은 이미 열었다
        return


@dataclass(frozen=True, slots=True)
class SocketConnector:
    """실소켓 연결기. 시험은 자체 서명 인증서를 믿는 `tls_context` 를 넣는다."""

    tls_context: Callable[[], ssl.SSLContext] = ssl.create_default_context

    def __call__(self, request: Request) -> RawReply:
        stage: Stage = "connect"
        sock: socket.socket | None = None
        try:
            family = socket.AF_INET6 if ":" in request.ip else socket.AF_INET
            raw = _DeadlineSocket(family, socket.SOCK_STREAM)
            sock = raw
            raw.deadline = request.deadline
            raw.settimeout(_remaining(request, request.connect_timeout))
            raw.connect((request.ip, request.port))
            peer = str(raw.getpeername()[0])
            if ipaddress.ip_address(peer) != ipaddress.ip_address(request.ip):
                raise OutboundFailed("connect", "none", "peer")
            if request.scheme == "https":
                stage = "tls"
                raw.settimeout(_remaining(request, request.deadline))
                context = self.tls_context()
                context.sslsocket_class = _DeadlineTLS
                wrapped = context.wrap_socket(raw, server_hostname=request.host)
                assert isinstance(wrapped, _DeadlineTLS)
                wrapped.deadline = request.deadline
                sock = wrapped
            return _exchange(request, sock)
        except OutboundFailed:
            raise
        except _Staged as staged:
            raise _failure(request, staged.stage, staged.__cause__) from staged.__cause__
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise _failure(request, stage, error) from error
        finally:
            if sock is not None:
                sock.close()


class _Staged(Exception):
    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self.stage: Stage = stage


def _exchange(request: Request, sock: socket.socket) -> RawReply:
    connection = _Pinned(request, sock)
    stage: Stage = "send"
    response: http.client.HTTPResponse | None = None
    try:
        connection.putrequest(request.method, request.target, skip_accept_encoding=True)
        for name, value in request.headers:
            connection.putheader(name, value)
        connection.endheaders(request.body or None)
        stage = "headers"
        response = connection.getresponse()
        stage = "body"
        body = bytearray()
        while len(body) <= request.max_bytes:
            chunk = response.read1(65536)
            if not chunk:
                break
            body += chunk
        if len(body) > request.max_bytes:
            raise OutboundFailed("body", "possible", "too_large")
        headers = {name.lower(): value for name, value in response.getheaders()}
        return RawReply(response.status, headers, bytes(body))
    except OutboundFailed:
        raise
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise _Staged(stage) from error
    finally:  # 응답 파일까지 닫아야 fd 가 풀린다(will_close 응답은 연결이 쥐지 않는다)
        if response is not None:
            response.close()
        connection.close()


def _remaining(request: Request, cap: float) -> float:
    remaining = request.deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("전체 시간 초과")
    return min(cap, remaining)


def _failure(request: Request, stage: Stage, error: BaseException | None) -> OutboundFailed:
    if isinstance(error, TimeoutError) or time.monotonic() >= request.deadline:
        reason = "timeout"
    else:
        reason = type(error).__name__ if error is not None else "error"
    return OutboundFailed(stage, effect_of(stage), reason)


@dataclass(frozen=True, slots=True)
class Network:
    """해석기·연결기·단조 시계·해석 풀. 기본은 실네트워크(`system_resolver`·`SocketConnector`)."""

    resolver: Resolver = system_resolver
    connector: Connector = field(default_factory=SocketConnector)
    monotonic: Callable[[], float] = time.monotonic
    pool: ResolverPool | None = None

    def resolve(self, host: str, port: int, deadline: float) -> list[str]:
        """마감 안에서 한 번 해석한다. 해석 실패(EAI_AGAIN 등 OSError) → `OutboundFailed(resolve,
        none, dns)` — 요청 바이트 0 의 실패라 다시 해도 된다. 거부는 해석 결과가 금지 대역일
        때만."""
        remaining = deadline - self.monotonic()
        if remaining <= 0:
            raise OutboundFailed("resolve", "none", "timeout")
        future = (self.pool or shared_pool()).submit(self.resolver, host, port)
        try:
            return future.result(timeout=remaining)
        except TimeoutError as error:  # concurrent.futures 의 시간 초과도 이것이다
            raise OutboundFailed("resolve", "none", "timeout") from error
        except OSError as error:
            raise OutboundFailed("resolve", "none", "dns") from error
