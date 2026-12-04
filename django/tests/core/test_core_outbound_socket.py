"""관문 실소켓 시험 하나 — 127.0.0.1 TLS 시험 서버(허용 목록)로 IP 고정·SNI·`Host`·
`getpeername`·전체 마감(1바이트씩 흘림). 이 프로세스의 루프백 소켓만 쓴다(실네트워크 없음).
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from django.test import override_settings

from sandcorp_kit.core.outbound import (
    Limits,
    Network,
    OutboundFailed,
    OutboundRefused,
    Transmitter,
    configured,
    public,
)
from sandcorp_kit.core.outbound.wire import SocketConnector
from tests.auth.test_auth_cimd_deadline import HOST, _certificate


@dataclass
class _Server:
    port: int
    cert: Path
    trickle: bool = False
    sni: list[str] = field(default_factory=list)
    requests: list[bytes] = field(default_factory=list)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[_Server]:
    cert, key = _certificate(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    listener = socket.create_server(("127.0.0.1", 0))
    state = _Server(listener.getsockname()[1], cert)
    stop = threading.Event()

    def on_sni(sock: ssl.SSLObject, name: str, ctx: ssl.SSLContext) -> None:
        state.sni.append(name)

    context.sni_callback = on_sni

    def serve() -> None:
        while not stop.is_set():
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            if stop.is_set():
                raw.close()
                return
            with context.wrap_socket(raw, server_side=True) as conn:
                state.requests.append(conn.recv(65536))
                if not state.trickle:
                    body = b'{"ok": true}'
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        + f"Content-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                    continue
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
                while not stop.wait(0.05):
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        break

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield state
    stop.set()
    with socket.create_connection(("127.0.0.1", state.port), 0.5):  # accept 를 깨운다
        pass
    listener.close()
    thread.join(2)


def _transmitter(server: _Server, limits: Limits) -> tuple[Network, str]:
    network = Network(
        resolver=lambda host, port: ["127.0.0.1"],
        connector=SocketConnector(lambda: ssl.create_default_context(cafile=server.cert)),
    )
    return network, f"https://{HOST}:{server.port}"


def _configured(origin: str, limits: Limits, network: Network) -> Transmitter:
    return configured("t", origins=[origin], limits=limits, network=network)


def test_real_socket_pins_ip_with_sni_and_total_deadline(server: _Server) -> None:
    network, origin = _transmitter(server, Limits.METADATA)
    with override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": [origin]}}):
        reply = _configured(origin, Limits.METADATA, network).fetch(f"{origin}/meta?x=1")
        assert reply.status == 200 and reply.json() == {"ok": True}
        assert server.sni == [HOST]  # 연결은 127.0.0.1, SNI·인증서는 원래 이름
        head = server.requests[0].decode()
        assert head.startswith("GET /meta?x=1 HTTP/1.1\r\n")
        assert f"Host: {HOST}:{server.port}\r\n" in head
        assert "Accept-Encoding: identity\r\n" in head

        server.trickle = True
        started = time.monotonic()
        with pytest.raises(OutboundFailed) as failed:
            _configured(origin, Limits(1.0, 0.4, 64 * 1024), network).fetch(f"{origin}/meta")
    assert (failed.value.stage, failed.value.effect, failed.value.reason) == (
        "body",
        "possible",
        "timeout",
    )
    assert time.monotonic() - started < 1.0


def test_real_socket_without_allow_list_is_refused(server: _Server) -> None:
    network, origin = _transmitter(server, Limits.METADATA)
    with pytest.raises(OutboundRefused) as refused:
        _configured(origin, Limits.METADATA, network).fetch(f"{origin}/meta")
    assert refused.value.reason == "private_address"
    with (
        override_settings(SANDCORP_KIT={"OUTBOUND": {"ALLOW": [origin]}}),
        pytest.raises(OutboundRefused) as public_refused,
    ):  # public 은 허용 목록을 보지 않는다
        public(Limits.METADATA, network=network).fetch(f"{origin}/meta")
    assert public_refused.value.reason == "port"
    assert server.requests == []
