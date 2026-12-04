"""`AUTH` 설정은 `auth_settings()` 한 입구로만 읽는다(날 `auth_section().get(...)` 읽기 없음)."""

from dataclasses import fields
from pathlib import Path

from django.test import override_settings

import sandcorp_kit
from sandcorp_kit.auth import conf
from sandcorp_kit.auth.conf import AuthSettings, auth_settings

ROOT = Path(sandcorp_kit.__file__).parent


def test_only_the_conf_module_touches_the_raw_auth_section() -> None:
    readers = sorted(
        str(path.relative_to(ROOT))
        for path in ROOT.rglob("*.py")
        if "auth_section" in path.read_text() and path.name != "conf.py"
    )
    assert readers == []


def test_every_settings_key_has_exactly_one_field() -> None:
    attrs = [field.name for field in fields(AuthSettings)]
    assert sorted(conf._FIELDS.values()) == sorted(attrs)


@override_settings(SANDCORP_KIT={})
def test_defaults_without_a_section() -> None:
    assert auth_settings().cimd_max_clients == conf.CIMD_MAX_CLIENTS == 1000
    assert auth_settings().modes == conf.DEFAULT_MODES
