"""설정 점검 — SMS·LMS 계정에 등록된 발신번호(계정 `OPTIONS.SENDER`)가 있어야 하고, 메일이 SMTP 로
나가면 시간 한도(`EMAIL_TIMEOUT`, 6.1 `MAILERS` 는 `OPTIONS.timeout`)와 TLS(`EMAIL_USE_TLS`·
`EMAIL_USE_SSL`, 6.1 `OPTIONS.use_tls`·`use_ssl`)가 있어야 한다."""

import warnings
from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.conf import settings
from django.core import checks
from django.core.mail.backends.smtp import EmailBackend as SmtpBackend
from django.utils.module_loading import import_string

from sandcorp_kit.core.mail import DEFAULT_INNER, GUARDED_BACKEND, inner_backend_path


@checks.register(checks.Tags.compatibility)
def check_sender(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """계정마다 — SMS·LMS 키가 가리키는 계정의 어댑터 `required_options` 에 `SENDER` 가 있으면
    (솔라피) 그 계정 `OPTIONS.SENDER` 가 있어야 한다(M0.1 「발신번호」). fake 는 보지 않는다.

    기본으로 채운 키는 계정 항목이 있을 때만 본다(문자를 안 쓰는 배포를 막지 않는다 — 지금 조건
    「솔라피 설정이 있거나 문자 채널을 명시」와 같다). 바인딩 자체의 오류는 `kit_core.E151` 몫이다.
    """
    from sandcorp_kit.core.ext import SlotMisconfigured, boundary
    from sandcorp_kit.notify.slots import channel

    missing: dict[str, str] = {}  # 계정 ID → 표시
    for key in ("sms", "lms"):
        try:
            choice = boundary.choose(channel, key)
            cls = boundary.load(channel, choice.adapter)
            listed = choice.alias in boundary.accounts_of(channel, choice.adapter)
            if "SENDER" not in cls.required_options or not (choice.source == "settings" or listed):
                continue
            ref, options = boundary.account(channel, choice.adapter, choice.alias)
        except SlotMisconfigured:
            continue
        if not options.get("SENDER"):
            missing[ref.id] = f"{ref.adapter}/{ref.alias}"
    return [
        checks.Error(
            f"SMS·LMS 발신번호가 없다 — 계정 {shown}",
            hint=f"SANDCORP_KIT['ADAPTERS']['notify.channel'][{shown.split('/')[0]!r}]"
            f"[{shown.split('/')[1]!r}]['OPTIONS']['SENDER'] 에 대행사에 등록한 발신번호를 넣는다",
            id="kit_notify.E001",
        )
        for shown in missing.values()
    ]


@checks.register(checks.Tags.compatibility)
def check_smtp_timeout(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """SMTP 메일(notify smtp 채널·비밀번호 재설정 메일)에 시간 한도가 없으면 경고 — 없으면 멈춘
    서버에 워커·요청이 끝없이 묶인다(core.md 「관문 밖」 SMTP). 설정만 읽는다 — 메일러를 만들지
    않는다(6.1 SMTP 는 만들 때 `OPTIONS.host` 를 요구한다)."""
    path, options = _default_mailer()
    if options.get("timeout") is None and _is_smtp(path):
        return [
            checks.Warning(
                "SMTP 메일에 시간 한도가 없다",
                hint="EMAIL_TIMEOUT(Django 6.1 MAILERS 는 OPTIONS 의 timeout)을 초 단위로 둔다",
                id="kit_notify.W001",
            )
        ]
    return []


@checks.register(checks.Tags.compatibility)
def check_smtp_tls(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """SMTP 메일(notify smtp 채널 ①·비밀번호 재설정 메일 ②)이 TLS 없이 나가면 경고 — 인증 정보·
    재설정 링크가 평문으로 간다. TLS 를 켜면 Django SMTP 백엔드가 인증서·이름을 검증한다
    (`ssl.create_default_context`). 설정만 읽는다."""
    path, options = _default_mailer()
    if _is_smtp(path) and not (options.get("use_tls") or options.get("use_ssl")):
        return [
            checks.Warning(
                "SMTP 메일이 TLS 없이 나간다",
                hint="EMAIL_USE_TLS 또는 EMAIL_USE_SSL(Django 6.1 MAILERS 는 OPTIONS 의 "
                "use_tls·use_ssl)을 켠다",
                id="kit_notify.W002",
            )
        ]
    return []


def _default_mailer() -> tuple[str, Mapping[str, object]]:
    """기본 메일 연결의 (백엔드 경로 — `GuardedBackend` 면 안의 것, 옵션 timeout·use_tls·
    use_ssl)."""
    if hasattr(settings, "MAILERS"):
        mailers = cast(Mapping[str, Mapping[str, object]], settings.MAILERS)
        config = mailers.get("default", {})
        options = cast(Mapping[str, object], config.get("OPTIONS", {}))
        path = str(config.get("BACKEND", DEFAULT_INNER))
    else:
        with warnings.catch_warnings():  # 6.1 의 EMAIL_* 사용 중단 경고 — 읽기만
            warnings.simplefilter("ignore")
            path = str(settings.EMAIL_BACKEND)
            options = {
                "timeout": settings.EMAIL_TIMEOUT,
                "use_tls": settings.EMAIL_USE_TLS,
                "use_ssl": settings.EMAIL_USE_SSL,
            }
    if path == GUARDED_BACKEND:
        path = inner_backend_path()
    return path, options


def _is_smtp(path: str) -> bool:
    try:
        backend = import_string(path)
    except ImportError:
        return False  # 잘못된 경로는 Django 가 보낼 때 알린다
    return isinstance(backend, type) and issubclass(backend, SmtpBackend)
