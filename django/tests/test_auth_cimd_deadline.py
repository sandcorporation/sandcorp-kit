"""CIMD 받기의 전체 마감(§4 M2 「연결 3초·전체 5초」)과 클라이언트 행 상한.

느리게 흘리는 가짜 TLS 서버는 이 프로세스의 루프백 소켓이다(실네트워크 없음).
"""

from __future__ import annotations

import datetime as dt
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import recorded_cimd

HOST = "cimd.test"
CLAUDE = Path(__file__).resolve().parents[2] / "spec/vectors/auth/cimd/claude-ai.json"
CLAUDE_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"


def _certificate(directory: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    start = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(start)
        .not_valid_after(start + dt.timedelta(days=36500))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@pytest.fixture
def trickle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """헤더를 내고 본문을 0.05초마다 1바이트씩 흘리는 TLS 서버. 포트를 낸다."""
    cert, key = _certificate(tmp_path)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    monkeypatch.setattr(cimd, "tls_context", lambda: ssl.create_default_context(cafile=cert))
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def serve() -> None:
        raw, _ = listener.accept()
        with server_context.wrap_socket(raw, server_side=True) as conn:
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n")
            while not stop.wait(0.05):
                try:
                    conn.sendall(b" ")
                except OSError:
                    return

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield listener.getsockname()[1]
    stop.set()
    listener.close()
    thread.join(2)


def test_trickling_server_hits_total_deadline(trickle: int) -> None:
    started = time.monotonic()
    call = cimd.Connect(
        ip="127.0.0.1",
        host=HOST,
        port=trickle,
        target="/meta",
        timeout=3.0,
        deadline=started + 0.4,
        max_bytes=cimd.MAX_BYTES,
    )
    with pytest.raises(TimeoutError):
        cimd.https_connector(call)
    assert time.monotonic() - started < 1.0


@pytest.mark.django_db
def test_cimd_rows_are_capped() -> None:
    OAuthClient.objects.create(
        client_id="https://old.example/meta",
        name="old",
        type=OAuthClient.Type.PUBLIC,
        metadata_url="https://old.example/meta",
        metadata_expires_at=dt.datetime(2000, 1, 1, tzinfo=dt.UTC),
        created_at=dt.datetime(2000, 1, 1, tzinfo=dt.UTC),
    )
    kit = {"AUTH": {"CIMD": True, "CIMD_MAX_CLIENTS": 1}}
    with override_settings(SANDCORP_KIT=kit), cimd.use_fetcher(recorded_cimd(CLAUDE)):
        # 지났고 아무도 쓰지 않은 행은 지우고 새 행을 받는다
        assert cimd.client_from_metadata(CLAUDE_ID) is not None
        assert list(OAuthClient.objects.values_list("client_id", flat=True)) == [CLAUDE_ID]
    full = {"AUTH": {"CIMD": True, "CIMD_MAX_CLIENTS": 0}}
    OAuthClient.objects.all().delete()
    with override_settings(SANDCORP_KIT=full), cimd.use_fetcher(recorded_cimd(CLAUDE)):
        assert cimd.client_from_metadata(CLAUDE_ID) is None
    assert not OAuthClient.objects.exists()
    assert AuditEvent.objects.filter(action="auth.cimd.rejected", meta__reason="capacity").exists()


def test_slow_dns_counts_against_total_deadline() -> None:
    """이름 해석이 멈춰도 전체 5초 안에서 끊는다 — 남은 시간이 0.05초면 0.05초만 기다린다(#61)."""
    release = threading.Event()
    calls: list[str] = []

    def stuck_resolver(host: str, port: int) -> list[str]:
        calls.append(host)
        release.wait(5)
        return ["93.184.216.34"]

    ticks = iter([0.0])  # 시작 시각 0 → 마감 5. 그 뒤로는 마감 0.05초 전.

    def clock() -> float:
        return next(ticks, cimd.TOTAL_TIMEOUT - 0.05)

    fetch = cimd.SafeFetcher(resolver=stuck_resolver, monotonic=clock)
    started = time.monotonic()
    try:
        with pytest.raises(cimd.CimdRejected) as rejected:
            fetch(f"https://{HOST}/meta")
    finally:
        release.set()
    assert rejected.value.reason == "timeout"
    assert calls == [HOST]
    assert time.monotonic() - started < 1.0


def test_dns_failure_inside_deadline_is_dns() -> None:
    def failing(host: str, port: int) -> list[str]:
        raise socket.gaierror("no such host")

    with pytest.raises(cimd.CimdRejected) as rejected:
        cimd.SafeFetcher(resolver=failing)(f"https://{HOST}/meta")
    assert rejected.value.reason == "dns"
