"""e2e 전용 설정(MD5 비밀번호 해시)은 `KIT_E2E=1` 없이는 import 되지 않는다."""

import importlib
import sys
from types import ModuleType

import pytest
from django.core.exceptions import ImproperlyConfigured

MODULE = "config.settings_e2e"


def _fresh_import() -> ModuleType:
    sys.modules.pop(MODULE, None)
    try:
        return importlib.import_module(MODULE)
    finally:
        sys.modules.pop(MODULE, None)


def test_e2e_표시가_없으면_import_실패(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KIT_E2E", raising=False)
    with pytest.raises(ImproperlyConfigured, match="KIT_E2E=1"):
        _fresh_import()


def test_e2e_표시가_1이_아니면_import_실패(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KIT_E2E", "0")
    with pytest.raises(ImproperlyConfigured):
        _fresh_import()


def test_e2e_표시가_있으면_해시만_싸다(monkeypatch: pytest.MonkeyPatch) -> None:
    from config import settings

    monkeypatch.setenv("KIT_E2E", "1")
    module = _fresh_import()
    assert module.PASSWORD_HASHERS == ["django.contrib.auth.hashers.MD5PasswordHasher"]
    # 운영 설정(settings.py)은 건드리지 않는다.
    assert settings.__dict__.get("PASSWORD_HASHERS") != module.PASSWORD_HASHERS
