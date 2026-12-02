"""`TRUSTED_ISSUERS[i]["typ"]` — 허용 헤더 `typ`(#156). 벡터가 못 보는 설정 모양만 본다."""

import pytest
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from sandcorp_kit.auth.tokens import ACCESS_TOKEN_TYP, parse_typ


@pytest.mark.parametrize(
    ("raw", "parsed"),
    [
        (None, (ACCESS_TOKEN_TYP,)),
        ("JWT", ("jwt",)),
        ("application/at+jwt", (ACCESS_TOKEN_TYP,)),
        (["at+jwt", "JWT", "jwt"], (ACCESS_TOKEN_TYP, "jwt")),
        ("", ()),
    ],
)
def test_parse_typ(raw: object, parsed: tuple[str, ...]) -> None:
    assert parse_typ(raw) == parsed


@pytest.mark.parametrize("bad", [[], [""], [1], 7, {"typ": "JWT"}, b"JWT"])
def test_parse_typ_refuses_bad_shapes(bad: object) -> None:
    with pytest.raises(ImproperlyConfigured):
        parse_typ(bad)


def _checked(typ: object) -> set[str]:
    issuer = {"iss": "https://i.test", "jwks_uri": "https://i.test/j", "audience": "https://a.test"}
    settings = {"AUTH": {"MODES": ["resource_server"], "TRUSTED_ISSUERS": [issuer | {"typ": typ}]}}
    with override_settings(SANDCORP_KIT=settings):
        return {m.id for m in run_checks() if m.id}


@pytest.mark.parametrize("bad", [[], [""], 7])
def test_system_check_flags_a_bad_typ(bad: object) -> None:
    assert "kit_auth.E007" in _checked(bad)


@pytest.mark.parametrize("good", ["at+jwt", ["at+jwt", "JWT"], ""])
def test_system_check_accepts_a_typ(good: object) -> None:
    assert "kit_auth.E007" not in _checked(good)
