"""옛 설정 키가 남아 있으면 `kit_core.W181` — 경고 없이 무시되지 않는다."""

import pytest
from django.conf import settings
from django.test import override_settings

from sandcorp_kit.core.checks import REMOVED_SETTINGS, check_removed_settings


def _kit(**sections: object) -> dict[str, object]:
    return {**settings.SANDCORP_KIT, **sections}


def test_demo_settings_keep_no_removed_key() -> None:
    assert check_removed_settings() == []


@pytest.mark.parametrize(("section", "key"), sorted(REMOVED_SETTINGS))
def test_removed_key_is_warned(section: str, key: str) -> None:
    with override_settings(SANDCORP_KIT=_kit(**{section: {key: "x"}})):
        found = check_removed_settings()
    assert [(w.id, section in w.msg and key in w.msg) for w in found] == [("kit_core.W181", True)]


def test_other_keys_of_the_section_are_fine() -> None:
    with override_settings(SANDCORP_KIT=_kit(AUTH={"LOGIN_ID_IN_AUDIT": "hash"})):
        assert check_removed_settings() == []
