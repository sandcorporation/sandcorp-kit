"""소셜 로그인 시험 도우미 — 가짜 제공자 셋과 HTTP 흐름."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, cast

from django.conf import settings
from django.test import Client

from sandcorp_kit.auth.jwks import clear_jwks_caches
from sandcorp_kit.auth.outbound import use_network
from sandcorp_kit.auth.testing import FakeProviders
from tests.vectors import VECTORS

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

RECORDED = VECTORS / "auth" / "recorded"


def clients() -> dict[str, tuple[str, str]]:
    """설정 `AUTH.PROVIDERS` 의 (client_id, client_secret)."""
    kit = cast(dict[str, dict[str, dict[str, dict[str, str]]]], settings.SANDCORP_KIT)
    configured = kit["AUTH"]["PROVIDERS"]
    return {name: (c["client_id"], c["client_secret"]) for name, c in configured.items()}


@contextmanager
def fake_providers() -> Iterator[FakeProviders]:
    fakes = FakeProviders(RECORDED, clients())
    clear_jwks_caches()
    with use_network(fakes.network):
        yield fakes
    clear_jwks_caches()


def start(client: Client, provider: str, intent: str = "login", next_url: str = "") -> str:
    query = {"intent": intent} | ({"next": next_url} if next_url else {})
    response = client.get(f"/kit/auth/social/{provider}/start/", query)
    assert response.status_code == 302, response.content
    return str(response["Location"])


def callback(client: Client, provider: str, query: dict[str, str]) -> "Response":
    return client.get(f"/kit/auth/social/{provider}/callback/", query)


def social_login(
    client: Client,
    fakes: FakeProviders,
    provider: str,
    sub: str,
    *,
    intent: str = "login",
    email: str = "",
    name: str = "",
) -> "Response":
    url = start(client, provider, intent)
    return callback(client, provider, fakes.authorize(url, sub=sub, email=email, name=name))
