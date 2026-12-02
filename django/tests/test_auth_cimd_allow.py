"""`AUTH.CIMD_ALLOW` — 공개 데모(K33)는 허용 목록의 클라이언트 주소만 조회한다.

목록 밖의 주소는 문서를 받으러 나가지 않고(연결 0) 보안 기록 `not_allowed` 만 남긴다.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.test import override_settings

from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth import cimd
from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.server import find_client
from sandcorp_kit.auth.testing import recorded_cimd
from sandcorp_kit.core.clock import now

CLAUDE = Path(__file__).resolve().parents[2] / "spec/vectors/auth/cimd/claude-ai.json"
CLAUDE_ID = "https://claude.ai/oauth/mcp-oauth-client-metadata"
KIT = {"AUTH": {"CIMD": True, "CIMD_ALLOW": [CLAUDE_ID], "CIMD_SCOPES": ["booking.read"]}}

pytestmark = pytest.mark.django_db


def _never(url: str) -> cimd.Fetched:
    raise AssertionError(f"허용 목록 밖의 주소를 받으러 나갔다: {url}")


def test_listed_client_is_fetched() -> None:
    with override_settings(SANDCORP_KIT=KIT), cimd.use_fetcher(recorded_cimd(CLAUDE)):
        client = cimd.client_from_metadata(CLAUDE_ID)
    assert client is not None and client.client_id == CLAUDE_ID


@pytest.mark.parametrize(
    "url", ["https://evil.test/meta", CLAUDE_ID + "/", CLAUDE_ID.upper(), "https://claude.ai/x"]
)
def test_unlisted_address_is_never_fetched(url: str) -> None:
    with override_settings(SANDCORP_KIT=KIT), cimd.use_fetcher(_never):
        assert cimd.client_from_metadata(url) is None
        assert find_client(url) is None
    assert not OAuthClient.objects.filter(client_id=url).exists()
    assert AuditEvent.objects.filter(
        action="auth.cimd.rejected", meta__reason="not_allowed"
    ).exists()


def test_a_cached_row_for_an_unlisted_address_is_not_served() -> None:
    OAuthClient.objects.create(
        client_id="https://old.test/meta",
        name="old",
        type=OAuthClient.Type.PUBLIC,
        metadata_url="https://old.test/meta",
        metadata_expires_at=now().replace(year=2999),
        created_at=now(),
    )
    with override_settings(SANDCORP_KIT=KIT), cimd.use_fetcher(_never):
        assert cimd.client_from_metadata("https://old.test/meta") is None


def test_without_a_list_every_public_address_is_still_allowed() -> None:
    kit = {"AUTH": {"CIMD": True, "CIMD_SCOPES": []}}
    with override_settings(SANDCORP_KIT=kit), cimd.use_fetcher(recorded_cimd(CLAUDE)):
        assert cimd.client_from_metadata(CLAUDE_ID) is not None
