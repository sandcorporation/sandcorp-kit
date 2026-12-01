"""설정 점검 — SMS·LMS 를 쓰면 등록된 발신번호(`NOTIFY.SENDER`)가 있어야 하고, 메일이 SMTP 로
나가면 시간 한도(`EMAIL_TIMEOUT`, 6.1 `MAILERS` 는 `OPTIONS.timeout`)가 있어야 한다."""

import warnings
from collections.abc import Mapping, Sequence
from typing import cast

from django.apps import AppConfig
from django.conf import settings
from django.core import checks
from django.core.mail.backends.smtp import EmailBackend as SmtpBackend
from django.utils.module_loading import import_string

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.mail import DEFAULT_INNER, GUARDED_BACKEND, inner_backend_path


@checks.register(checks.Tags.compatibility)
def check_sender(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    notify = cast(Mapping[str, object], kit_settings().get("NOTIFY", {}))
    channels = cast(Mapping[str, str], notify.get("CHANNELS", {}))
    texts = "SOLAPI" in notify or bool({"sms", "lms", "alimtalk"} & channels.keys())
    if texts and not notify.get("SENDER"):
        return [
            checks.Error(
                "SMS·LMS 발신번호가 없다",
                hint="SANDCORP_KIT['NOTIFY']['SENDER'] 에 대행사에 등록한 발신번호를 넣는다",
                id="kit_notify.E001",
            )
        ]
    return []


@checks.register(checks.Tags.compatibility)
def check_smtp_timeout(
    app_configs: Sequence[AppConfig] | None = None, **kwargs: object
) -> list[checks.CheckMessage]:
    """SMTP 메일(notify smtp 채널·비밀번호 재설정 메일)에 시간 한도가 없으면 경고 — 없으면 멈춘
    서버에 워커·요청이 끝없이 묶인다(core.md 「관문 밖」 SMTP). 설정만 읽는다 — 메일러를 만들지
    않는다(6.1 SMTP 는 만들 때 `OPTIONS.host` 를 요구한다)."""
    path, timeout = _default_mailer()
    if path == GUARDED_BACKEND:
        path = inner_backend_path()
    if timeout is None and _is_smtp(path):
        return [
            checks.Warning(
                "SMTP 메일에 시간 한도가 없다",
                hint="EMAIL_TIMEOUT(Django 6.1 MAILERS 는 OPTIONS 의 timeout)을 초 단위로 둔다",
                id="kit_notify.W001",
            )
        ]
    return []


def _default_mailer() -> tuple[str, object]:
    """기본 메일 연결의 (백엔드 경로, 시간 한도)."""
    if hasattr(settings, "MAILERS"):
        mailers = cast(Mapping[str, Mapping[str, object]], settings.MAILERS)
        config = mailers.get("default", {})
        options = cast(Mapping[str, object], config.get("OPTIONS", {}))
        return str(config.get("BACKEND", DEFAULT_INNER)), options.get("timeout")
    with warnings.catch_warnings():  # 6.1 의 EMAIL_BACKEND·EMAIL_TIMEOUT 사용 중단 경고 — 읽기만
        warnings.simplefilter("ignore")
        return str(settings.EMAIL_BACKEND), settings.EMAIL_TIMEOUT


def _is_smtp(path: str) -> bool:
    try:
        backend = import_string(path)
    except ImportError:
        return False  # 잘못된 경로는 Django 가 보낼 때 알린다
    return isinstance(backend, type) and issubclass(backend, SmtpBackend)
