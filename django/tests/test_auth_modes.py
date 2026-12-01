"""`SANDCORP_KIT["AUTH"]["MODES"]` — 기본 `["session"]`, 값마다 실제로 켜고 끈다(#66)."""

from collections.abc import Mapping

import pytest
from django.core.checks import run_checks
from django.test import Client, override_settings

from sandcorp_kit.auth.conf import modes
from sandcorp_kit.auth.tokens import trusted_issuers

IDP = {"iss": "https://idp.test", "jwks_uri": "https://idp.test/jwks", "audience": "api"}


def _ids(kit: Mapping[str, object]) -> set[str | None]:
    with override_settings(SANDCORP_KIT=kit):
        return {m.id for m in run_checks(include_deployment_checks=False)}


def test_default_is_session_only() -> None:
    with override_settings(SANDCORP_KIT={}):
        assert modes() == {"session"}


def test_unknown_mode_is_a_check_error() -> None:
    assert "kit_auth.E001" in _ids({"AUTH": {"MODES": ["session", "sesion"]}})
    assert "kit_auth.E001" in _ids({"AUTH": {"MODES": "session"}})
    assert "kit_auth.E001" not in _ids({"AUTH": {"MODES": ["session"]}})


def test_trusted_issuers_need_resource_server_mode() -> None:
    with override_settings(SANDCORP_KIT={"AUTH": {"TRUSTED_ISSUERS": [IDP]}}):
        assert trusted_issuers() == []
    kit = {"AUTH": {"MODES": ["resource_server"], "TRUSTED_ISSUERS": [IDP]}}
    with override_settings(SANDCORP_KIT=kit):
        assert [i.iss for i in trusted_issuers()] == ["https://idp.test"]
    assert "kit_auth.W006" in _ids({"AUTH": {"TRUSTED_ISSUERS": [IDP]}})
    assert "kit_auth.W006" not in _ids(kit)


@pytest.mark.django_db
def test_session_http_is_off_without_session_mode() -> None:
    with override_settings(SANDCORP_KIT={"AUTH": {"MODES": ["authorization_server"]}}):
        assert Client().get("/kit/auth/session/").status_code == 404
    with override_settings(SANDCORP_KIT={"AUTH": {"MODES": ["session"]}}):
        assert Client().get("/kit/auth/session/").status_code != 404


@pytest.mark.django_db
def test_authorization_server_is_off_without_its_mode() -> None:
    path = "/.well-known/oauth-authorization-server"
    with override_settings(SANDCORP_KIT={"AUTH": {"MODES": ["session"]}}):
        assert Client().get(path).status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/oauth/authorize"),
        ("post", "/oauth/token"),
        ("post", "/oauth/revoke"),
        ("get", "/oauth/userinfo"),
        ("get", "/oauth/jwks.json"),
        ("get", "/oauth/consents"),
        ("post", "/oauth/consents/1/revoke"),
        ("get", "/.well-known/openid-configuration"),
    ],
)
def test_every_authorization_server_endpoint_is_off_without_its_mode(
    method: str, path: str
) -> None:
    with override_settings(SANDCORP_KIT={"AUTH": {"MODES": ["session"]}}):
        assert getattr(Client(), method)(path).status_code == 404
