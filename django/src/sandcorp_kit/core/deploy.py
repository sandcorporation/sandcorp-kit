"""운영 배포 점검(M14 「설정 점검」) — `kit_check` 가 부른다.

DEBUG·`SECRET_KEY`·서명 키·암호화 키·TLS·백업 설정을 본다. 구성만 보고 네트워크를 부르지 않는다.
설정은 `SANDCORP_KIT["BACKUP"]`(`STATUS_FILE`·`DESTINATION`)와 어댑터 계정의 `SIGNING_KEY`.
`TESTING`(시험 settings)에서는 `kit_check` 가 기본으로 건너뛴다(`--deploy` 로 강제).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from django.apps import apps
from django.conf import settings

from sandcorp_kit.core import crypto
from sandcorp_kit.core.conf import kit_settings, tenancy
from sandcorp_kit.core.errors import KitConfigError

MIN_SECRET_LENGTH = 50
MIN_SIGNING_KEY_LENGTH = 32
MIN_UNIQUE_CHARS = 5


@dataclass(frozen=True, slots=True)
class Finding:
    name: str
    message: str
    warning: bool = False  # 경고는 종료 코드를 바꾸지 않는다


def backup_settings() -> Mapping[str, object]:
    value = kit_settings().get("BACKUP", {})
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def backup_status_file() -> Path | None:
    raw = backup_settings().get("STATUS_FILE")
    return Path(str(raw)) if raw else None


def findings() -> list[Finding]:
    found: list[Finding] = []
    found.extend(_debug_and_secret())
    found.extend(_signing_keys())
    found.extend(_encryption_keys())
    found.extend(_tls())
    found.extend(_backup())
    found.extend(_watchdog())
    return found


def _debug_and_secret() -> list[Finding]:
    found: list[Finding] = []
    if settings.DEBUG:
        found.append(Finding("debug", "DEBUG 가 켜져 있다"))
    secret = str(settings.SECRET_KEY)
    if (
        secret.startswith("django-insecure-")
        or len(secret) < MIN_SECRET_LENGTH
        or len(set(secret)) < MIN_UNIQUE_CHARS
    ):
        found.append(Finding("secret", "SECRET_KEY 가 짧거나 예측하기 쉽다(50자 이상)"))
    hosts = list(settings.ALLOWED_HOSTS)
    if not hosts or "*" in hosts:
        found.append(Finding("allowed_hosts", "ALLOWED_HOSTS 가 비었거나 `*` 다"))
    return found


def _signing_keys() -> list[Finding]:
    """어댑터 계정이 `SIGNING_KEY` 옵션을 줬다면 충분히 길어야 한다(없으면 SECRET_KEY 소금)."""
    found: list[Finding] = []
    adapters = kit_settings().get("ADAPTERS", {})
    if not isinstance(adapters, Mapping):
        return found
    for slot, by_adapter in sorted(cast(Mapping[str, object], adapters).items()):
        if not isinstance(by_adapter, Mapping):
            continue
        for adapter, accounts in sorted(cast(Mapping[str, object], by_adapter).items()):
            if not isinstance(accounts, Mapping):
                continue
            for alias, entry in sorted(cast(Mapping[str, object], accounts).items()):
                options = entry.get("OPTIONS") if isinstance(entry, Mapping) else None
                key = options.get("SIGNING_KEY") if isinstance(options, Mapping) else None
                if key is not None and len(str(key)) < MIN_SIGNING_KEY_LENGTH:
                    where = f"{slot}/{adapter}/{alias}"
                    short = f"SIGNING_KEY 가 짧다(최소 {MIN_SIGNING_KEY_LENGTH}자)"
                    found.append(Finding("signing_key", f"{where}: {short}"))
    return found


def _encryption_keys() -> list[Finding]:
    """개인정보 앱이 있으면 운영 암호화 키·블라인드 인덱스 키가 있어야 한다(개발 키는 경고)."""
    if not apps.is_installed("sandcorp_kit.privacy"):
        return []
    try:
        ring = crypto.keys()
    except KitConfigError as error:
        return [Finding("encryption_key", str(error))]
    if crypto.DEV_KID in ring.operating:
        return [
            Finding("encryption_key", "개발 암호화 키를 쓰고 있다(데모·시험 전용)", warning=True)
        ]
    return []


def _tls() -> list[Finding]:
    found: list[Finding] = []
    if not settings.SESSION_COOKIE_SECURE or not settings.CSRF_COOKIE_SECURE:
        found.append(Finding("tls", "SESSION_COOKIE_SECURE·CSRF_COOKIE_SECURE 가 꺼져 있다"))
    if not settings.SECURE_SSL_REDIRECT and not settings.SECURE_PROXY_SSL_HEADER:
        found.append(
            Finding(
                "tls",
                "https 요청을 알아볼 수 없다 — SECURE_PROXY_SSL_HEADER(프록시 뒤) 또는"
                " SECURE_SSL_REDIRECT",
            )
        )
    if not settings.SECURE_HSTS_SECONDS:
        found.append(Finding("tls", "SECURE_HSTS_SECONDS 가 0 이다", warning=True))
    return found


def _backup() -> list[Finding]:
    conf = backup_settings()
    if not conf.get("STATUS_FILE") or not conf.get("DESTINATION"):
        return [
            Finding(
                "backup",
                'SANDCORP_KIT["BACKUP"] 에 STATUS_FILE(백업 결과 기록)과 DESTINATION 이 필요하다',
            )
        ]
    return _ledger_apart_from_backup(str(conf["DESTINATION"]))


def _watchdog() -> list[Finding]:
    """다중 테넌트에서 알림 채널은 테넌트 문맥이 있어야 해석된다 — 감시에 `TENANT` 가 필요하다."""
    conf = kit_settings().get("WATCHDOG", {})
    if not isinstance(conf, Mapping):
        return []
    watch = cast(Mapping[str, object], conf)
    if not (watch.get("EMAIL") or watch.get("SMS")) or watch.get("TENANT"):
        return []
    if tenancy() != "multi":
        return []
    return [Finding("watchdog", 'SANDCORP_KIT["WATCHDOG"]["TENANT"] 가 필요하다(다중 테넌트)')]


def _ledger_apart_from_backup(destination: str) -> list[Finding]:
    """파기 원장 폴더는 백업 경로 안에 두지 않는다(복원이 원장을 되돌리면 파기 근거가 사라진다)."""
    if "://" in destination:
        return []
    root = _ledger_root()
    if root is None:
        return []
    dest = Path(destination).resolve()
    try:
        inside = root.resolve().is_relative_to(dest) or dest.is_relative_to(root.resolve())
    except OSError:
        inside = False
    if inside:
        return [Finding("backup", "파기 원장 폴더가 백업 경로와 겹친다 — 따로 둔다")]
    return []


def _ledger_root() -> Path | None:
    adapters = kit_settings().get("ADAPTERS", {})
    if not isinstance(adapters, Mapping):
        return None
    local = cast(Mapping[str, object], adapters).get("privacy.ledger")
    accounts = local.get("local") if isinstance(local, Mapping) else None
    if not isinstance(accounts, Mapping):
        return None
    for entry in cast(Mapping[str, object], accounts).values():
        options = entry.get("OPTIONS") if isinstance(entry, Mapping) else None
        root = options.get("ROOT") if isinstance(options, Mapping) else None
        if root:
            return Path(str(root))
    return None
