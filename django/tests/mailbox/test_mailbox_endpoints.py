"""`ENDPOINTS` 설정과 설정 점검 E001·E002·E003 — DB 없이 설정·점검 함수만 본다."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import pytest
from django.conf import settings
from django.core.checks import Warning
from django.test import override_settings

from sandcorp_kit.core.errors import KitConfigError
from sandcorp_kit.mailbox import checks, conf
from sandcorp_kit.mailbox.providers import HttpProvider

SERVER = "http://127.0.0.1:8811"
GOOD = {name: f"{SERVER}/{name}" for name in conf.ENDPOINT_NAMES}
_HTTP_KEYS = {
    "MICROSOFT_CLIENT_ID": "id-ms",
    "MICROSOFT_CLIENT_SECRET": "fake-secret-ms",
}


def _kit(*, testing: bool = True, **mailbox: Any) -> Any:
    base = dict(cast(Mapping[str, Any], settings.SANDCORP_KIT))
    base["MAILBOX"] = {**base.get("MAILBOX", {}), **mailbox}
    base["TESTING"] = testing
    return override_settings(SANDCORP_KIT=base)


def _ids(found: list[Any]) -> list[str]:
    return [str(message.id) for message in found]


# --- ENDPOINTS 읽기 ---


def test_no_endpoints_means_the_providers_own_addresses() -> None:
    assert conf.endpoint_overrides() == {}
    assert conf.endpoint("graph", "https://graph.example") == "https://graph.example"


def test_endpoints_replace_the_provider_addresses_where_fakes_are_allowed() -> None:
    with _kit(ENDPOINTS=GOOD):
        assert conf.endpoint("graph", "https://x.example") == f"{SERVER}/graph"
        bare = HttpProvider.__new__(HttpProvider)  # 주소만 보므로 어댑터 상자 없이
        assert bare._base("ms_login") == f"{SERVER}/ms_login"


@pytest.mark.parametrize(
    "bad",
    [
        {"nope": SERVER},
        {"graph": "ftp://127.0.0.1/graph"},
        {"graph": "http://"},
        {"graph": f"{SERVER}/graph?x=1"},
        {"graph": 5},
        "not-a-dict",
    ],
)
def test_malformed_endpoints_are_a_config_error(bad: object) -> None:
    with _kit(ENDPOINTS=bad), pytest.raises(KitConfigError):
        conf.endpoint_overrides()


def test_a_changed_endpoint_is_refused_at_runtime_in_production_too() -> None:
    with _kit(testing=False, ENDPOINTS=GOOD), pytest.raises(KitConfigError):
        conf.endpoint("graph", "https://graph.microsoft.com")


# --- E003 ---


def test_e003_stops_start_up_when_endpoints_change_in_production() -> None:
    with _kit(testing=False, ENDPOINTS=GOOD):
        assert _ids(checks.check_endpoints()) == ["kit_mailbox.E003"]


@pytest.mark.parametrize("flag", ["DEMO_MODE", "ALLOW_FAKE", "TESTING"])
def test_e003_is_quiet_where_fakes_are_allowed(flag: str) -> None:
    base = {**settings.SANDCORP_KIT, "TESTING": False, flag: True, "MAILBOX": {"ENDPOINTS": GOOD}}
    with override_settings(SANDCORP_KIT=base):
        assert checks.check_endpoints() == []


def test_e003_is_quiet_with_debug() -> None:
    with _kit(testing=False, ENDPOINTS=GOOD), override_settings(DEBUG=True):
        assert checks.check_endpoints() == []


def test_e003_is_quiet_without_endpoints_and_for_the_default_values() -> None:
    with _kit(testing=False):
        assert checks.check_endpoints() == []
    same = {name: url for name, url in HttpProvider.endpoints.items()}
    with _kit(testing=False, ENDPOINTS=same):
        assert checks.check_endpoints() == []


def test_e003_reports_a_malformed_endpoints_setting() -> None:
    with _kit(ENDPOINTS={"graph": "ftp://x"}):
        assert _ids(checks.check_endpoints()) == ["kit_mailbox.E003"]


# --- E001 ---


@pytest.mark.parametrize("name", ["REDIRECT_URI", "RETURN_URL"])
def test_e001_names_the_missing_setting(name: str) -> None:
    with _kit(**cast("dict[str, Any]", {name: ""})):
        found = checks.check_required()
    assert _ids(found) == ["kit_mailbox.E001"] and name in found[0].msg


# --- E002 ---


def _http(options: Mapping[str, str]) -> Any:
    base = dict(cast(Mapping[str, Any], settings.SANDCORP_KIT))
    base["ADAPTERS"] = {
        "mailbox.provider": {"http": {"default": {"ID": "mb", "OPTIONS": dict(options)}}}
    }
    base["SLOTS"] = {"mailbox.provider": "http"}
    base["TESTING"] = True
    return override_settings(SANDCORP_KIT=base)


def test_e002_is_quiet_without_an_http_account() -> None:
    assert checks.check_account() == []


def test_no_client_key_pair_is_a_warning_not_an_error() -> None:
    with _http({}):
        found = checks.check_account()
    assert _ids(found) == ["kit_mailbox.W001"]
    assert isinstance(found[0], Warning) and "메일함 연결이 꺼진다" in str(found[0].hint)


def test_e002_wants_one_complete_client_key_pair() -> None:
    with _http(_HTTP_KEYS):
        assert checks.check_account() == []
    with _http({"GOOGLE_CLIENT_ID": "g", "GOOGLE_CLIENT_SECRET": "gs"}):
        assert checks.check_account() == []


def test_e002_refuses_a_half_pair_and_names_only_the_missing_key() -> None:
    with _http({"MICROSOFT_CLIENT_ID": "id-ms"}):
        found = checks.check_account()
    assert _ids(found) == ["kit_mailbox.E002"]
    assert "MICROSOFT_CLIENT_SECRET" in found[0].msg
    assert "id-ms" not in found[0].msg  # 값은 찍지 않는다


# --- 설정된 공급자·미설정 연결 시작 ---


def _provider(options: Mapping[str, str]) -> HttpProvider:
    from sandcorp_kit.core.ext import AccountRef

    return HttpProvider(
        dict(options), account=AccountRef("mailbox.provider", "http", "default", "mb")
    )


def test_configured_providers_lists_only_complete_pairs() -> None:
    both = {
        "GOOGLE_CLIENT_ID": "g",
        "GOOGLE_CLIENT_SECRET": "gs",
        "MICROSOFT_CLIENT_ID": "m",
        "MICROSOFT_CLIENT_SECRET": "ms",
    }
    assert _provider(both).configured_providers() == {"google", "microsoft"}
    assert _provider(
        {"GOOGLE_CLIENT_ID": "g", "GOOGLE_CLIENT_SECRET": "gs"}
    ).configured_providers() == {"google"}
    assert _provider({"MICROSOFT_CLIENT_ID": "m"}).configured_providers() == frozenset()
    assert _provider({}).configured_providers() == frozenset()


def test_starting_with_an_unconfigured_provider_is_rejected_not_a_500() -> None:
    from sandcorp_kit.core.errors import Rejected
    from sandcorp_kit.core.principal import Principal
    from sandcorp_kit.mailbox import service

    person = Principal(iss="kit:session", sub="1", kind="user", via="web", user_id="1")
    with _http({"GOOGLE_CLIENT_ID": "g", "GOOGLE_CLIENT_SECRET": "gs"}):
        assert service.configured_providers() == ["google"]  # Provider 는 문자열 enum
        with pytest.raises(Rejected) as caught:
            service._begin(person, None, "microsoft", intent="connect", scopes=())
    assert caught.value.code == "mailbox_not_configured"
    assert caught.value.status == 400
