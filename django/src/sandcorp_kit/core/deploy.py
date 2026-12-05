"""운영 배포 점검(M14 「설정 점검」) — `kit_check` 가 부른다.

DEBUG·`SECRET_KEY`·서명 키·암호화 키·TLS·백업 설정을 본다. 구성만 보고 네트워크를 부르지 않는다.
설정은 `SANDCORP_KIT["BACKUP"]`(`STATUS_FILE`·`DESTINATION`)와 어댑터 계정의 `SIGNING_KEY`.
`kit_check --deploy` 로만 돈다.

`demo_findings()` — 공개 데모(K33): 가짜 데이터만 있는지(`kit_check --demo`). fake 아닌 어댑터·
실제 키·실제 수신 번호·`example.com` 밖의 메일이 하나라도 있으면 찾음이다. 값은 출력하지 않는다.
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from django.apps import apps
from django.conf import settings
from django.db import models

from sandcorp_kit.core import crypto, phone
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
    found.extend(_inquiry())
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


def _inquiry() -> list[Finding]:
    """문의함(M16) 설정 — 접수 한도 범위·종류·`ALLOW_ATOMIC`·프록시 신뢰. 앱이 없으면 건너뛴다."""
    if not apps.is_installed("sandcorp_kit.inquiry"):
        return []
    found: list[Finding] = []
    raw = kit_settings().get("INQUIRY", {})
    section = cast(Mapping[str, object], raw) if isinstance(raw, Mapping) else {}
    limit_raw = section.get("LIMIT", {})
    limit = cast(Mapping[str, object], limit_raw) if isinstance(limit_raw, Mapping) else {}
    if limit.get("ALLOW_ATOMIC"):
        found.append(
            Finding(
                "inquiry_allow_atomic",
                'INQUIRY["LIMIT"]["ALLOW_ATOMIC"] 가 켜져 있다 — 시험 설정에서만 켠다'
                "(바깥 롤백이 접수 시도 셈을 지워 한도가 무력해진다)",
            )
        )
    for key in ("WINDOW", "MAX"):
        value = limit.get(key, 1)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            found.append(Finding("inquiry_limit", f'INQUIRY["LIMIT"]["{key}"] 는 1 이상의 정수다'))
    kinds = section.get("KINDS")
    if kinds is not None and not _is_kind_list(kinds):
        found.append(
            Finding("inquiry_kinds", 'INQUIRY["KINDS"] 는 겹치지 않는 비지 않은 글자 목록이다')
        )
    notify = section.get("NOTIFY")
    if isinstance(notify, Mapping) and bool(notify.get("TEMPLATE")) != bool(notify.get("TO")):
        found.append(
            Finding("inquiry_notify", 'INQUIRY["NOTIFY"] 는 TEMPLATE 과 TO 가 함께 있어야 한다')
        )
    audit = kit_settings().get("AUDIT", {})
    proxies = audit.get("TRUSTED_PROXIES") if isinstance(audit, Mapping) else None
    if not proxies:
        found.append(
            Finding(
                "inquiry_trusted_proxies",
                "AUDIT.TRUSTED_PROXIES 가 비어 있다 — 프록시 뒤라면 모든 방문자가 한 IP 로 셈된다"
                "(접수 한도가 한 사람 몫이 된다)",
                warning=True,
            )
        )
    return found


def _is_kind_list(value: object) -> bool:
    if not isinstance(value, list | tuple) or not value:
        return False
    names = [v for v in value if isinstance(v, str) and v.strip()]
    return len(names) == len(value) == len(set(names))


def template_findings() -> list[Finding]:
    """`REPLY_TEMPLATE`·`NOTIFY["TEMPLATE"]` 가 가리키는 notify 템플릿이 테넌트마다 있는가(DB)."""
    if not (apps.is_installed("sandcorp_kit.inquiry") and apps.is_installed("sandcorp_kit.notify")):
        return []
    from sandcorp_kit.core.context import with_tenant
    from sandcorp_kit.core.models import Tenant
    from sandcorp_kit.inquiry import conf
    from sandcorp_kit.notify.models import Template

    wanted = {
        name: key
        for name, key in (
            ("REPLY_TEMPLATE", conf.reply_template()),
            ('NOTIFY["TEMPLATE"]', conf.notify_template()),
        )
        if key
    }
    found: list[Finding] = []
    if not wanted:
        return found
    for tenant in Tenant.objects.order_by("pk"):
        with with_tenant(tenant):
            have = set(
                Template.objects.filter(key__in=wanted.values()).values_list("key", flat=True)
            )
        for name, key in wanted.items():
            if key not in have:
                found.append(
                    Finding(
                        "inquiry_template",
                        f"{name} 의 알림 템플릿 {key!r} 가 테넌트 {tenant.slug} 에 없다",
                    )
                )
    return found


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


# --- 공개 데모 점검(K33) ---
DEMO_PHONE_PREFIX = "0100000"  # 010-0000-xxxx
DEMO_MAIL_DOMAIN = "example.com"
_SECRET_OPTION = ("KEY", "SECRET", "TOKEN", "PASSWORD")
_CONTACT_NAMES = frozenset({"recipient", "signer_contact", "contact", "email"})


def demo_findings() -> list[Finding]:
    """공개 데모가 가짜 데이터만 쓰는지 본다(`DEMO_MODE=1` 일 때만 의미가 있다)."""
    found: list[Finding] = []
    if kit_settings().get("DEMO_MODE") is not True:
        found.append(Finding("demo_mode", 'SANDCORP_KIT["DEMO_MODE"] 가 꺼져 있다'))
    found.extend(_demo_adapters())
    found.extend(_demo_ai_routes())
    found.extend(_demo_keys())
    found.extend(_demo_contacts())
    return found


def _demo_adapters() -> list[Finding]:
    """fake 아닌 어댑터 바인딩과 계정 옵션의 비밀 값, 소셜 로그인 제공자."""
    found: list[Finding] = []
    adapters = kit_settings().get("ADAPTERS", {})
    if isinstance(adapters, Mapping):
        for slot, by_adapter in sorted(cast(Mapping[str, object], adapters).items()):
            if not isinstance(by_adapter, Mapping):
                continue
            for adapter, accounts in sorted(cast(Mapping[str, object], by_adapter).items()):
                if adapter != "fake":
                    found.append(Finding("demo_adapter", f"{slot}/{adapter}: fake 가 아니다"))
                found.extend(_secret_options(f"{slot}/{adapter}", accounts))
    slots = kit_settings().get("SLOTS", {})
    if isinstance(slots, Mapping):
        for slot, choice in sorted(cast(Mapping[str, object], slots).items()):
            names = choice.values() if isinstance(choice, Mapping) else [choice]
            for name in names:
                if name != "fake":
                    found.append(
                        Finding("demo_adapter", f"{slot}: 바인딩 {name!r} 은 fake 가 아니다")
                    )
    auth = kit_settings().get("AUTH", {})
    providers = auth.get("PROVIDERS") if isinstance(auth, Mapping) else None
    if providers:
        found.append(Finding("demo_provider", "소셜 로그인 제공자가 설정돼 있다(공개 데모는 끈다)"))
    found.extend(_mail_account())
    return found


def _mail_account() -> list[Finding]:
    """실제 메일 계정 — `EMAIL_HOST_USER`·`EMAIL_HOST_PASSWORD`, 6.1 의 `MAILERS` 옵션 안의 계정."""
    found: list[Finding] = []
    with warnings.catch_warnings():  # 6.1 의 EMAIL_* 사용 중단 경고 — 읽기만 한다
        warnings.simplefilter("ignore")
        for name in ("EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD"):
            if getattr(settings, name, ""):
                found.append(Finding("demo_key", f"{name} 에 값이 있다(실제 메일 계정)"))
        mailers = getattr(settings, "MAILERS", None)
    if isinstance(mailers, Mapping):
        for alias, config in sorted(cast(Mapping[str, object], mailers).items()):
            options = config.get("OPTIONS") if isinstance(config, Mapping) else None
            if isinstance(options, Mapping) and any(
                options.get(key) for key in ("username", "password", "host_user", "host_password")
            ):
                found.append(Finding("demo_key", f"MAILERS[{alias!r}] 에 메일 계정이 있다"))
    return found


def _secret_options(where: str, accounts: object) -> list[Finding]:
    found: list[Finding] = []
    if not isinstance(accounts, Mapping):
        return found
    for alias, entry in sorted(cast(Mapping[str, object], accounts).items()):
        options = entry.get("OPTIONS") if isinstance(entry, Mapping) else None
        if not isinstance(options, Mapping):
            continue
        for name, value in sorted(cast(Mapping[str, object], options).items()):
            if value and any(part in str(name).upper() for part in _SECRET_OPTION):
                found.append(Finding("demo_key", f"{where}/{alias}: 옵션 {name} 에 비밀 값이 있다"))
    return found


def _demo_ai_routes() -> list[Finding]:
    ai = kit_settings().get("AI", {})
    routes = ai.get("ROUTES") if isinstance(ai, Mapping) else None
    found: list[Finding] = []
    if isinstance(routes, Mapping):
        for purpose, chain in sorted(cast(Mapping[str, object], routes).items()):
            for model in chain if isinstance(chain, list | tuple) else []:
                if not str(model).startswith("fake:"):
                    found.append(Finding("demo_adapter", f"AI 경로 {purpose}: fake 모델이 아니다"))
    return found


def _demo_keys() -> list[Finding]:
    """암호화 키는 개발 키만 — 공개 데모에 실제 키를 두지 않는다."""
    if not apps.is_installed("sandcorp_kit.privacy"):
        return []
    try:
        ring = crypto.keys()
    except KitConfigError as error:
        return [Finding("demo_key", str(error))]
    if crypto.DEV_KID not in ring.operating or len(ring.operating) > 1:
        return [Finding("demo_key", "개발 암호화 키가 아닌 실제 키가 설정돼 있다")]
    return []


def _contact_fields(model: type[models.Model]) -> list[models.Field[object, object]]:
    found: list[models.Field[object, object]] = []
    for field in model._meta.concrete_fields:
        name = field.name.lower()
        phoneish = "phone" in name or name.endswith("_contact") or name in _CONTACT_NAMES
        if isinstance(field, models.EmailField) or phoneish:
            found.append(cast("models.Field[object, object]", field))
    return found


def _is_fake_contact(value: str) -> bool | None:
    """`True`(가짜)·`False`(실제로 읽힘)·`None`(연락처가 아님)."""
    text = value.strip()
    if not text:
        return None
    if "@" in text:
        return text.lower().rsplit("@", 1)[1] == DEMO_MAIL_DOMAIN
    try:
        number = phone.read(text)
    except phone.InvalidPhone:
        return None
    return number.kind == "mobile" and number.digits.startswith(DEMO_PHONE_PREFIX)


def _demo_contacts() -> list[Finding]:
    """저장된 연락처(번호·메일)가 모두 데모 범위(010-0000-xxxx·`example.com`)인지. 테넌트 전체."""
    found: list[Finding] = []
    for model in apps.get_models():
        if model._meta.proxy or not model._meta.managed:
            continue
        for field in _contact_fields(model):
            real = 0
            manager = model._base_manager  # check_tenancy: allow — 모든 테넌트를 훑는다
            rows = manager.values_list(field.name, flat=True)
            for value in rows.iterator():
                if isinstance(value, str) and _is_fake_contact(value) is False:
                    real += 1
            if real:
                label = f"{model._meta.label}.{field.name}"
                found.append(Finding("demo_contact", f"{label}: 데모 범위 밖의 연락처 {real}건"))
    return found
