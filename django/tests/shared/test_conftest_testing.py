"""conftest 가 `SANDCORP_KIT` override 에 `TESTING` 을 채워도 넘긴 딕셔너리는 그대로."""

from django.conf import settings
from django.test import override_settings

SHARED = {"TENANCY": "multi"}


def test_testing_flag_is_filled_without_touching_the_given_dict() -> None:
    with override_settings(SANDCORP_KIT=SHARED):
        assert settings.SANDCORP_KIT == {"TENANCY": "multi", "TESTING": True}
    assert SHARED == {"TENANCY": "multi"}


def test_explicit_testing_value_is_kept() -> None:
    with override_settings(SANDCORP_KIT={"TESTING": False}):
        assert settings.SANDCORP_KIT["TESTING"] is False
