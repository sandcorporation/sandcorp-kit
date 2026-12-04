"""CIMD 받기의 전체 마감(§4 M2 「연결 3초·전체 5초」)과 클라이언트 행 상한.

1바이트씩 흘리는 실소켓 마감은 관문 시험 `test_core_outbound_socket.py` 로 옮겼다.
"""

from __future__ import annotations

import datetime as dt
import socket
import threading
import time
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
from sandcorp_kit.core.outbound import Limits, Network, ResolverPool, public

HOST = "cimd.test"
CLAUDE = Path(__file__).resolve().parents[3] / "spec/vectors/auth/cimd/claude-ai.json"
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

    network = Network(resolver=stuck_resolver, monotonic=clock, pool=ResolverPool(1, 0))
    fetch = cimd.SafeFetcher(public(Limits.METADATA, network=network))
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

    fetch = cimd.SafeFetcher(public(network=Network(resolver=failing)))
    with pytest.raises(cimd.CimdRejected) as rejected:
        fetch(f"https://{HOST}/meta")
    assert rejected.value.reason == "dns"
