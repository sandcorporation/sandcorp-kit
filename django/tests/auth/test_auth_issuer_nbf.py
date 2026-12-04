"""`TRUSTED_ISSUERS[i]["check_nbf"]` — nbf 검사 켜고 끄기(#157). 벡터가 못 보는 설정 모양만 본다."""

import pytest
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from sandcorp_kit.auth.tokens import parse_check_nbf


@pytest.mark.parametrize(("raw", "parsed"), [(None, True), (True, True), (False, False)])
def test_parse_check_nbf(raw: object, parsed: bool) -> None:
    assert parse_check_nbf(raw) is parsed


@pytest.mark.parametrize("bad", [0, 1, "false", [], {}])
def test_parse_check_nbf_refuses_non_booleans(bad: object) -> None:
    with pytest.raises(ImproperlyConfigured):
        parse_check_nbf(bad)


def _checked(value: object) -> set[str]:
    issuer = {"iss": "https://i.test", "jwks_uri": "https://i.test/j", "audience": "https://a.test"}
    entry = issuer | {"check_nbf": value}
    settings = {"AUTH": {"MODES": ["resource_server"], "TRUSTED_ISSUERS": [entry]}}
    with override_settings(SANDCORP_KIT=settings):
        return {m.id for m in run_checks() if m.id}


@pytest.mark.parametrize("bad", ["false", 0])
def test_system_check_flags_a_non_boolean(bad: object) -> None:
    assert "kit_auth.E008" in _checked(bad)


@pytest.mark.parametrize("good", [True, False])
def test_system_check_accepts_a_boolean(good: bool) -> None:
    assert "kit_auth.E008" not in _checked(good)
