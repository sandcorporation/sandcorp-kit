"""오류 — `UsageLimitExceeded`(spec/modules/usage.md 「오류」, 계약표 `core.md`)."""

from __future__ import annotations

from collections.abc import Mapping

from sandcorp_kit.core.errors import FieldErrors, Rejected


class UsageLimitExceeded(Rejected):
    """한도 규칙을 넘었다 — 429 `usage_limit_exceeded` + `Retry-After`(창이 끝날 때까지 올림 초).

    같은 입력을 지금 다시 보내면 같은 결과(창이 끝나야 달라진다)라 `Rejected` 이고 워커는
    재시도로 바꾸지 않는다. `extra` 는 `rule`·`window` 뿐이다 — 한도 값·사용량은 응답에 내지
    않는다.
    """

    code = "usage_limit_exceeded"
    status = 429

    def __init__(
        self,
        message: str = "",
        *,
        rule: str = "",
        window: str = "",
        retry_after: int | None = None,
        code: str | None = None,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        merged = {"rule": rule, "window": window} if rule else {}
        merged.update(extra or {})
        super().__init__(message, code=code, fields=fields, extra=merged)
        self.retry_after = retry_after

    def headers(self) -> dict[str, str]:
        return {} if self.retry_after is None else {"Retry-After": str(self.retry_after)}
