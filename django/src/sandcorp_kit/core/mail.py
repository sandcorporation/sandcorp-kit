"""메일 효과 입구 — Django 메일 백엔드를 감싸 구독자 배달 중의 발송을 막는다(M0.2 ⑤).

배포 설정은 Django 의 기본 메일 연결(5.2–6.0 `EMAIL_BACKEND`, 6.1 `MAILERS`)을
`GuardedBackend` 로 두고, 실제 백엔드는 `SANDCORP_KIT["EMAIL_BACKEND"]`(기본 SMTP)에 둔다.
시스템 점검 `kit_core.E141` 이 감쌌는지 본다. 허용 메일 연결은 이 기본 연결 하나다
(`get_connection(backend=…)`·`smtplib.SMTP` 직접 사용은 banned-api).
"""

from __future__ import annotations

from collections.abc import Sequence
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from django.core.mail.backends.base import BaseEmailBackend
from django.utils.module_loading import import_string

from sandcorp_kit.core.conf import kit_settings
from sandcorp_kit.core.effects import guard_effect

if TYPE_CHECKING:
    from django.core.mail.message import EmailMessage

GUARDED_BACKEND = "sandcorp_kit.core.mail.GuardedBackend"
DEFAULT_INNER = "django.core.mail.backends.smtp.EmailBackend"


def inner_backend_path() -> str:
    return str(kit_settings().get("EMAIL_BACKEND", DEFAULT_INNER))


class GuardedBackend(BaseEmailBackend):
    """원래 백엔드를 만들고 그대로 넘긴다. `send_messages` 는 효과 입구(`guard_effect`)를 먼저 본다.

    생성 인자(5.2–6.0 `fail_silently`·연결 인자, 6.1 `alias`·`OPTIONS`)는 원래 백엔드에 그대로 간다.
    `BaseEmailBackend` 의 하위라 `isinstance` 가 참이다. 기반 `__init__` 은 부르지 않는다 —
    인자 검증은 원래 백엔드의 몫이고, 없는 속성은 `__getattr__` 로 원래 백엔드가 답한다.

    구독자 배달 표지(`ContextVar`)는 구독자가 따로 띄운 스레드에 전해지지 않아 그 스레드의
    발송은 가드를 지난다(Python 컨텍스트 규칙 — 구독자는 DB 쓰기와 `follow_up` 만 한다).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        path = inner_backend_path()
        if path == GUARDED_BACKEND:
            from sandcorp_kit.core.errors import KitConfigError

            raise KitConfigError(
                "SANDCORP_KIT['EMAIL_BACKEND'] 는 원래 백엔드다(GuardedBackend 아님)"
            )
        self.inner = import_string(path)(*args, **kwargs)

    def open(self) -> bool | None:
        return self.inner.open()  # type: ignore[no-any-return]

    def close(self) -> None:
        self.inner.close()

    def __enter__(self) -> Self:
        try:
            self.open()
        except Exception:
            self.close()  # 반쯤 열린 연결을 남기지 않는다(Django 기반 클래스와 같다)
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def send_messages(self, email_messages: Sequence[EmailMessage]) -> int:
        guard_effect("메일 send_messages")
        return int(self.inner.send_messages(email_messages))

    def __getattr__(self, name: str) -> Any:
        if name == "inner":  # 생성 실패 뒤 — 되돌이 없이
            raise AttributeError(name)
        return getattr(self.inner, name)
