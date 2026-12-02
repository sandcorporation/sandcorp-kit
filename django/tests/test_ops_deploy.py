"""배포 점검(M14 「설정 점검」, K32) — DEBUG·SECRET·서명 키·암호화 키·TLS·백업.

입구: 관리 명령 `kit_check`(기본·`--deploy`)와 `core.deploy.findings`.
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import override_settings

from sandcorp_kit.core import crypto, deploy
from sandcorp_kit.core.errors import KitConfigError

GOOD_SECRET = "k7Qm2xVb9Lw4Zr8Tn3Yc6Hd1Jf5Sg0PaUe7XoIvBtNiMzCqAyRkDhEwGlFj"


def _kit(tmp_path: Path, **extra: object) -> dict[str, object]:
    kit: dict[str, object] = {
        **settings.SANDCORP_KIT,
        "BACKUP": {
            "STATUS_FILE": str(tmp_path / "status.json"),
            "DESTINATION": str(tmp_path / "b"),
        },
    }
    kit.update(extra)
    return kit


@pytest.fixture
def production(tmp_path: Path) -> Iterator[None]:
    """모든 항목이 맞는 운영 설정(시험이라 암호화 키만 개발 키 경고)."""
    with override_settings(
        DEBUG=False,
        SECRET_KEY=GOOD_SECRET,
        ALLOWED_HOSTS=["demo.example.com"],
        SESSION_COOKIE_SECURE=True,
        CSRF_COOKIE_SECURE=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
        SECURE_HSTS_SECONDS=31536000,
        SANDCORP_KIT=_kit(tmp_path),
    ):
        yield


def _names(*, warning: bool = False) -> list[str]:
    return sorted(f.name for f in deploy.findings() if f.warning is warning)


def test_a_correct_production_setup_has_no_failures(production: None) -> None:
    assert _names() == []


@pytest.mark.parametrize(
    ("name", "overrides"),
    [
        ("debug", {"DEBUG": True}),
        ("secret", {"SECRET_KEY": "django-insecure-abc"}),
        ("secret", {"SECRET_KEY": "짧은-비밀"}),
        ("secret", {"SECRET_KEY": "a" * 60}),
        ("allowed_hosts", {"ALLOWED_HOSTS": []}),
        ("allowed_hosts", {"ALLOWED_HOSTS": ["*"]}),
        ("tls", {"SESSION_COOKIE_SECURE": False}),
        ("tls", {"CSRF_COOKIE_SECURE": False}),
        ("tls", {"SECURE_PROXY_SSL_HEADER": None, "SECURE_SSL_REDIRECT": False}),
    ],
)
def test_each_setting_is_refused(production: None, name: str, overrides: dict[str, object]) -> None:
    with override_settings(**overrides):
        assert name in _names()


def test_https_by_redirect_is_enough(production: None) -> None:
    with override_settings(SECURE_PROXY_SSL_HEADER=None, SECURE_SSL_REDIRECT=True):
        assert _names() == []


def test_hsts_off_is_only_a_warning(production: None) -> None:
    with override_settings(SECURE_HSTS_SECONDS=0):
        assert _names() == []
        assert _names(warning=True) == ["encryption_key", "tls"]


def test_short_signing_key_is_refused(production: None, tmp_path: Path) -> None:
    adapters = {
        "storage.backend": {
            "local": {"default": {"ID": "l", "OPTIONS": {"ROOT": "/s", "SIGNING_KEY": "short"}}}
        }
    }
    with override_settings(SANDCORP_KIT=_kit(tmp_path, ADAPTERS=adapters)):
        found = [f for f in deploy.findings() if f.name == "signing_key"]
    assert [f.message.split(":")[0] for f in found] == ["storage.backend/local/default"]
    assert "short" not in found[0].message  # 키 값은 나가지 않는다


def test_missing_encryption_key_is_refused(
    production: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def none() -> crypto.KeySet:
        raise KitConfigError("암호화 키가 없다")

    monkeypatch.setattr(crypto, "keys", none)
    assert "encryption_key" in _names()


def test_a_development_key_is_a_warning(production: None) -> None:
    assert _names(warning=True) == ["encryption_key"]  # 시험 settings 는 개발 키로 돈다


@pytest.mark.parametrize(
    "backup",
    [None, {}, {"STATUS_FILE": "/s.json"}, {"DESTINATION": "/b"}],
)
def test_backup_needs_status_file_and_destination(
    production: None, tmp_path: Path, backup: dict[str, str] | None
) -> None:
    kit = _kit(tmp_path)
    kit.pop("BACKUP")
    if backup is not None:
        kit["BACKUP"] = backup
    with override_settings(SANDCORP_KIT=kit):
        assert _names() == ["backup"]


def test_watchdog_needs_a_tenant_when_multi(production: None, tmp_path: Path) -> None:
    kit = _kit(tmp_path, WATCHDOG={"EMAIL": ["ops@example.com"]})
    with override_settings(SANDCORP_KIT=kit):
        assert _names() == ["watchdog"]
    kit = _kit(tmp_path, WATCHDOG={"EMAIL": ["ops@example.com"], "TENANT": "hanbit"})
    with override_settings(SANDCORP_KIT=kit):
        assert _names() == []


def test_the_purge_ledger_stays_outside_the_backup_path(production: None, tmp_path: Path) -> None:
    ledger = {
        "privacy.ledger": {
            "local": {"default": {"ID": "p", "OPTIONS": {"ROOT": str(tmp_path / "b" / "led")}}}
        }
    }
    with override_settings(SANDCORP_KIT=_kit(tmp_path, ADAPTERS=ledger)):
        found = [f for f in deploy.findings() if f.name == "backup"]
    assert len(found) == 1 and "원장" in found[0].message
    elsewhere = {
        "privacy.ledger": {
            "local": {"default": {"ID": "p", "OPTIONS": {"ROOT": str(tmp_path / "led")}}}
        }
    }
    with override_settings(SANDCORP_KIT=_kit(tmp_path, ADAPTERS=elsewhere)):
        assert _names() == []


def test_a_remote_destination_cannot_hold_the_local_ledger_check(
    production: None, tmp_path: Path
) -> None:
    kit = _kit(tmp_path, BACKUP={"STATUS_FILE": "/s.json", "DESTINATION": "s3://bucket/kit"})
    with override_settings(SANDCORP_KIT=kit):
        assert _names() == []


# --- 입구: kit_check ---


def test_kit_check_deploy_flag_fails_on_a_weak_setup(db: None) -> None:
    err = io.StringIO()
    with pytest.raises(CommandError):
        call_command("kit_check", "--deploy", stdout=io.StringIO(), stderr=err)
    assert "배포 backup:" in err.getvalue()  # 시험 settings 에는 백업 설정이 없다


def test_kit_check_skips_deploy_checks_under_testing_unless_forced(
    db: None, production: None
) -> None:
    with override_settings(DEBUG=True):
        call_command("kit_check", stdout=io.StringIO(), stderr=io.StringIO())  # TESTING 은 건너뜀
        with pytest.raises(CommandError):
            call_command("kit_check", "--deploy", stdout=io.StringIO(), stderr=io.StringIO())


def test_kit_check_runs_deploy_checks_by_default_outside_testing(
    db: None, production: None
) -> None:
    kit = {**settings.SANDCORP_KIT, "TESTING": False}
    err = io.StringIO()
    with override_settings(SANDCORP_KIT=kit, DEBUG=True), pytest.raises(CommandError):
        call_command("kit_check", stdout=io.StringIO(), stderr=err)
    assert "배포 debug:" in err.getvalue()


def test_kit_check_passes_a_production_setup(db: None, production: None) -> None:
    out, err = io.StringIO(), io.StringIO()
    call_command("kit_check", "--deploy", stdout=out, stderr=err)
    assert "kit_check: 문제 없음" in out.getvalue()
    assert "경고: 배포 encryption_key" in err.getvalue()
