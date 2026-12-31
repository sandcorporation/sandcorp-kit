"""extras 경계 검사(무거운 의존성은 extras).

extras 조합 하나만 깔린 환경에서 그 조합이 약속한 앱을 켜고 모듈을 import 한 뒤 시스템 점검을 돈다.
CI `extras` 잡이 조합마다 `uv sync --locked --no-default-groups [--extra …]` 뒤에 부른다.

    python tools/check_extras.py none|auth|mcp|auth+mcp|documents|privacy|ninja
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from dataclasses import dataclass

BASE_APPS = (
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "sandcorp_kit.core",
    "sandcorp_kit.audit",
    "sandcorp_kit.perm",
)
BASE_MODULES = (
    "sandcorp_kit.core.listing",
    # /readyz 판정과 watchdog 이 같이 쓴다 — HTTP 층 없이 적재된다.
    "sandcorp_kit.core.health",
    "sandcorp_kit.core.watchdog",
    "sandcorp_kit.core.middleware",
    # HTTP 층(`ninja` extra) 없이도 적재된다 — 서비스·URL 되짚기·점검은 ninja 를 import 하지 않는다.
    "sandcorp_kit.core.reverse",
    "sandcorp_kit.audit.history",
    "sandcorp_kit.audit.middleware",
    "sandcorp_kit.audit.record",
    "sandcorp_kit.perm.check",
    "sandcorp_kit.perm.effective",
)
PRIVACY_MODULES = (
    "sandcorp_kit.privacy.reveal",
    "sandcorp_kit.privacy.review",
    "sandcorp_kit.privacy.masking",
    # cryptography 없이도 적재된다 — 봉인할 때 처음 import 한다.
    "sandcorp_kit.core.crypto",
    "sandcorp_kit.core.encfields",
    "sandcorp_kit.privacy.keys",
    "sandcorp_kit.privacy.retention",
)
AUTH_MODULES = (
    "sandcorp_kit.auth.resource",
    "sandcorp_kit.auth.session",
)


@dataclass(frozen=True)
class Combo:
    apps: tuple[str, ...]
    modes: tuple[str, ...]
    modules: tuple[str, ...]
    absent: tuple[str, ...]  # 이 조합에 깔리지 않아야 하는 배포물(검사 자체의 전제)


COMBOS = {
    # privacy 는 extras 가 없다 — 최소 설치(extras 없음)에서도 켜져 돌아야 한다.
    "none": Combo(
        (*BASE_APPS, "sandcorp_kit.privacy"),
        (),
        (*BASE_MODULES, *PRIVACY_MODULES),
        # pytest: 시험 도구(`core.db_testing`·…)를 부르지 않는 앱은 pytest 없이 뜬다.
        (
            *("jwt", "authlib", "pydantic", "ninja", "boto3", "weasyprint", "cryptography"),
            *("redis", "pytest"),
        ),
    ),
    "auth": Combo(
        (*BASE_APPS, "sandcorp_kit.auth"),
        ("session", "authorization_server", "resource_server"),
        (*BASE_MODULES, *AUTH_MODULES, "sandcorp_kit.auth.server"),
        ("pydantic", "ninja"),
    ),
    # MCP 는 자원 서버로만 토큰을 검증한다 — 인가 서버(authlib) 없이 돈다.
    "mcp": Combo(
        (*BASE_APPS, "sandcorp_kit.auth", "sandcorp_kit.mcp"),
        ("session", "resource_server"),
        (*BASE_MODULES, *AUTH_MODULES, "sandcorp_kit.mcp.protocol", "sandcorp_kit.mcp.toolset"),
        ("authlib", "ninja"),
    ),
    # 문서 PDF 는 렌더러(weasyprint)만 extra 로 들어온다 — 부모는 그것을 import 하지 않는다.
    "documents": Combo(
        (*BASE_APPS, "sandcorp_kit.storage", "sandcorp_kit.documents"),
        (),
        (
            *BASE_MODULES,
            "sandcorp_kit.documents.service",
            "sandcorp_kit.documents.render",
            "sandcorp_kit.documents.serialize",
        ),
        ("jwt", "authlib", "pydantic", "ninja", "boto3"),
    ),
    # 필드 암호화(cryptography)만 extra 로 들어온다 — 봉인·풀기가 실제로 돈다(아래 `run`).
    "privacy": Combo(
        (*BASE_APPS, "sandcorp_kit.privacy"),
        (),
        (*BASE_MODULES, *PRIVACY_MODULES),
        ("jwt", "authlib", "pydantic", "ninja", "boto3", "weasyprint"),
    ),
    "auth+mcp": Combo(
        (*BASE_APPS, "sandcorp_kit.auth", "sandcorp_kit.mcp"),
        ("session", "authorization_server", "resource_server"),
        (
            *BASE_MODULES,
            *AUTH_MODULES,
            "sandcorp_kit.auth.server",
            "sandcorp_kit.mcp.protocol",
            "sandcorp_kit.mcp.toolset",
        ),
        ("ninja",),
    ),
    # 모듈의 HTTP 층(`<모듈>.http`)이 django-ninja 로 적재된다. 다른 extra 는 그 모듈 자신이 쓰는
    # 것(`sheets` 의 openpyxl)만 깔고, 아래 배포물은 없어도 된다.
    "ninja": Combo(
        (
            *BASE_APPS,
            "sandcorp_kit.privacy",
            "sandcorp_kit.usage",
            "sandcorp_kit.ai",
            "sandcorp_kit.payments",
            "sandcorp_kit.commerce",
            "sandcorp_kit.storage",
            "sandcorp_kit.documents",
            "sandcorp_kit.sheets",
            "sandcorp_kit.auth",
            "sandcorp_kit.jobs",
            "sandcorp_kit.inquiry",
            "sandcorp_kit.mailbox",
            "sandcorp_kit.mcp",
            "sandcorp_kit.notify",
            "sandcorp_kit.slack",
        ),
        ("session",),
        (
            *BASE_MODULES,
            "sandcorp_kit.core.api",
            "sandcorp_kit.core.http",
            "sandcorp_kit.audit.http",
            "sandcorp_kit.perm.http",
            "sandcorp_kit.privacy.http",
            "sandcorp_kit.usage.http",
            "sandcorp_kit.ai.http",
            "sandcorp_kit.payments.http",
            "sandcorp_kit.commerce.http",
            "sandcorp_kit.documents.http",
            "sandcorp_kit.storage.http",
            "sandcorp_kit.sheets.http",
            "sandcorp_kit.auth.http",
            "sandcorp_kit.inquiry.http",
            "sandcorp_kit.mailbox.http",
            "sandcorp_kit.mcp.http",
            "sandcorp_kit.notify.http",
            "sandcorp_kit.slack.http",
        ),
        # `auth.http` 의 소셜 로그인이 `auth` extra(pyjwt)를 쓴다. `mcp.http` 는 pydantic(ninja 가
        # 데려온다)·pyjwt 만 쓴다.
        ("boto3", "weasyprint", "redis"),
    ),
}


def run(name: str) -> None:
    combo = COMBOS[name]
    present = [pkg for pkg in combo.absent if importlib.util.find_spec(pkg) is not None]
    if present:
        raise SystemExit(f"{name}: 깔리지 않아야 할 배포물이 있다 {present}")

    import django
    from django.conf import settings
    from django.core.management import call_command

    kit: dict[str, object] = {"TENANCY": "single"}
    if "sandcorp_kit.auth" in combo.apps:
        kit["AUTH"] = {
            "MODES": list(combo.modes),
            "ISSUER": "https://api.example.test",
            "RESOURCES": ["https://api.example.test/mcp"],
            "KEY_ENCRYPTION_KEY": "extras-check",
        }
    if {"sandcorp_kit.storage", "sandcorp_kit.payments"} & set(combo.apps) or name == "privacy":
        # 파일 저장소·결제의 기본 어댑터는 fake 다(실제 어댑터는 앱이 고른다)
        kit["ALLOW_FAKE"] = True
    if "sandcorp_kit.slack" in combo.apps:  # kit_slack.E001 — 필수 설정(문서 예시 값)
        kit["SLACK"] = {
            "SIGNING_SECRET": "8f742231b10e8888abcd99yyyzzz85a5",
            "REDIRECT_URI": "https://app.example.test/kit/slack/oauth/callback/",
        }
    if "sandcorp_kit.mailbox" in combo.apps:  # kit_mailbox.E001 — 필수 설정(문서 예시 값)
        kit["MAILBOX"] = {
            "REDIRECT_URI": "https://app.example.test/kit/mailbox/oauth/callback/",
            "RETURN_URL": "https://app.example.test/settings/mailbox",
        }
    # 기본 메일 연결은 구독자 메일 가드(kit_core.E141). 6.1 은 MAILERS, 그 전은 EMAIL_BACKEND.
    guarded = "sandcorp_kit.core.mail.GuardedBackend"
    mail: dict[str, object] = (
        {"MAILERS": {"default": {"BACKEND": guarded}}}
        if django.VERSION >= (6, 1)
        else {"EMAIL_BACKEND": guarded}
    )
    boundary = ["sandcorp_kit.auth.middleware.CredentialBoundary"] if "AUTH" in kit else []
    settings.configure(
        INSTALLED_APPS=list(combo.apps),
        MIDDLEWARE=[
            *boundary,
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.middleware.csrf.CsrfViewMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
        ],
        SESSION_COOKIE_SECURE=True,
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
        USE_TZ=True,
        SECRET_KEY="extras-check",
        ROOT_URLCONF=__name__,
        SANDCORP_KIT=kit,
        # 서명 요청 점검(알림 앱·서명 주소·감사 사슬)은 서명을 쓰는 설치의 몫 — 여긴 적재만 본다.
        SILENCED_SYSTEM_CHECKS=(
            ["kit_documents.W002", "kit_documents.W003", "kit_documents.W004"]
            if "sandcorp_kit.documents" in combo.apps
            else []
        )
        # ninja 조합에는 렌더러·pypdf(`documents` extra)가 없다 — HTTP 층이 적재되는지만 본다.
        # 메일 연결의 시간 한도·TLS(`kit_notify.W001`·`W002`)도 같다.
        + (
            ["kit_documents.W001", "kit_documents.W005", "kit_notify.W001", "kit_notify.W002"]
            if name == "ninja"
            else []
        ),
        **mail,
    )
    django.setup()
    for module in combo.modules:
        importlib.import_module(module)
    call_command("check", fail_level="WARNING")
    if name == "privacy":
        _seal_roundtrip()
    print(f"{name}: 앱 {len(combo.apps)}개·모듈 {len(combo.modules)}개 통과")


def _seal_roundtrip() -> None:
    """개발 키(`ALLOW_FAKE`)로 봉인했다 푼다 — extra 로 깔린 cryptography 가 쓰인다."""
    from sandcorp_kit.core import crypto

    token = crypto.seal("extras", "check.model.field")
    if not token.startswith("enc1:") or crypto.unseal(token, "check.model.field") != "extras":
        raise SystemExit("privacy: 봉인·풀기가 맞지 않는다")


urlpatterns: list[object] = []

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMBOS:
        raise SystemExit(f"사용: check_extras.py {'|'.join(COMBOS)}")
    run(sys.argv[1])
