from django.apps import apps


def test_kit_core_is_installed_under_its_label() -> None:
    assert apps.get_app_config("kit_core").name == "sandcorp_kit.core"
