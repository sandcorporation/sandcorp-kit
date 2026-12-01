"""시험 도우미 — 키트 인가 서버(authorize → token → refresh)."""

from __future__ import annotations

import copy
import urllib.parse
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.test import Client, override_settings

from sandcorp_kit.auth.models import OAuthClient
from sandcorp_kit.auth.testing import pkce_pair

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse as Response

API = "https://api.academy.test/api"
MCP = "https://api.academy.test/mcp"
CALLBACK = "https://app.academy.test/callback"


class HttpsClient(Client):
    """늘 https 로 부른다(authlib 은 http 요청을 `insecure_transport` 로 거부한다)."""

    def generic(self, *args: Any, **kwargs: Any) -> Any:  # Any: Django 서명 그대로
        kwargs["secure"] = True
        return super().generic(*args, **kwargs)


def https(**headers: str) -> Client:
    return HttpsClient(headers=headers)


def auth_settings(**auth: object) -> override_settings:
    """데모 설정의 `SANDCORP_KIT["AUTH"]` 에 덮어쓴다."""
    kit = copy.deepcopy(settings.SANDCORP_KIT)
    cast(dict[str, object], kit["AUTH"]).update(auth)
    return override_settings(SANDCORP_KIT=kit)


def oauth_client(
    client_id: str = "academy-app",
    *,
    scopes: tuple[str, ...] = ("booking.read", "booking.update"),
    first_party: bool = True,
    secret: str | None = None,
    redirect_uris: tuple[str, ...] = (CALLBACK,),
) -> OAuthClient:
    return OAuthClient.objects.create(
        client_id=client_id,
        name=client_id,
        type=OAuthClient.Type.PUBLIC if secret is None else OAuthClient.Type.CONFIDENTIAL,
        secret_hash="" if secret is None else make_password(secret),
        redirect_uris=list(redirect_uris),
        allowed_scopes=list(scopes),
        first_party=first_party,
        created_at=datetime.now(UTC),
    )


def drop_none(base: Mapping[str, object], overrides: Mapping[str, object]) -> dict[str, str]:
    merged = {**base, **overrides}
    return {key: str(value) for key, value in merged.items() if value is not None}


def authorize_params(
    verifier: str, *, client_id: str = "academy-app", scope: str = "booking.read", **extra: object
) -> dict[str, str]:
    _, challenge = pkce_pair(verifier)
    base = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "scope": scope,
        "state": "st-1",
        "resource": API,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return drop_none(base, extra)


def redirect_query(response: Response) -> dict[str, str]:
    assert response.status_code == 302, response.content
    query = urllib.parse.urlsplit(response["Location"]).query
    return dict(urllib.parse.parse_qsl(query))


def post_form(http: Client, url: str, form: Mapping[str, str], **headers: str) -> Response:
    body = urllib.parse.urlencode(form)
    return http.post(url, body, "application/x-www-form-urlencoded", headers=headers)


def exchange(http: Client, code: str, verifier: str, **extra: object) -> Response:
    base = {
        "grant_type": "authorization_code",
        "client_id": "academy-app",
        "code": code,
        "redirect_uri": CALLBACK,
        "resource": API,
        "code_verifier": verifier,
    }
    return post_form(http, "/oauth/token", drop_none(base, extra))


def refresh(http: Client, token: str, **extra: object) -> Response:
    base = {
        "grant_type": "refresh_token",
        "client_id": "academy-app",
        "refresh_token": token,
        "resource": API,
    }
    return post_form(http, "/oauth/token", drop_none(base, extra))


def sign_in(user_id: int | str, tenant: str = "hanbit") -> Client:
    """로그인한 브라우저. 테넌트는 `X-Tenant` 로 고른다."""
    from django.contrib.auth.models import User

    http = https(**{"X-Tenant": tenant})
    http.force_login(User.objects.get(pk=user_id))
    return http


def issue(http: Client, verifier: str = "v" * 43, **authorize: str) -> dict[str, str]:
    """로그인한 브라우저로 authorize → token. 토큰 응답 JSON."""
    code = redirect_query(http.get("/oauth/authorize", authorize_params(verifier, **authorize)))
    response = exchange(https(), code["code"], verifier, resource=authorize.get("resource", API))
    assert response.status_code == 200, response.content
    data: dict[str, str] = response.json()
    return data
