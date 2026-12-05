"""오류 — `UsageLimitExceeded`·`LimitKeyMissing`·`UsageUnavailable`(spec/modules/usage.md 「오류」,
계약표 `core.md`)."""

from __future__ import annotations

from collections.abc import Mapping

from sandcorp_kit.core.errors import Conflict, FieldErrors, KitConfigError, Rejected, Transient


class UsageLimitExceeded(Rejected):
    """한도 규칙을 넘었다 — 429 `usage_limit_exceeded` + `Retry-After`(창이 끝날 때까지 올림 초).

    같은 입력을 지금 다시 보내면 같은 결과(창이 끝나야 달라진다)라 `Rejected` 이고 워커는
    재시도로 바꾸지 않는다. `extra` 는 `rule`·`window` 뿐이다 — 한도 값·사용량은 응답에 내지
    않는다. 누적 창은 끝이 없어 `Retry-After` 가 없다(`retry_after=None`).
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


class LimitKeyMissing(Rejected):
    """맞는 `key:<이름>` 규칙의 키 값이 호출에 없다 — 400 `limit_key_missing`.

    빠뜨려서 한도를 우회하지 못하게 hard 규칙은 닫힌 쪽(거절)으로 간다. 같은 입력을 다시 보내도
    같은 결과라 `Rejected`. `extra` 는 `rule` 뿐이다.
    """

    code = "limit_key_missing"
    status = 400

    def __init__(
        self,
        message: str = "",
        *,
        rule: str = "",
        code: str | None = None,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        merged = {"rule": rule} if rule else {}
        merged.update(extra or {})
        super().__init__(message, code=code, fields=fields, extra=merged)


class UsageUnavailable(Transient):
    """캐시 길 hard 규칙의 캐시 오류 — 503 `usage_unavailable` + `Retry-After: 1`(고정).

    DB 로 대신 세지 않고(정본이 둘이 되는 것을 막는다) 닫힌 쪽으로 거절한다.
    일시 오류라 `Transient`.
    """

    code = "usage_unavailable"
    status = 503

    def __init__(
        self,
        message: str = "",
        *,
        code: str | None = None,
        fields: FieldErrors | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message, code=code, fields=fields, extra=extra, retry_after=1)


class UnknownRule(Rejected):
    """`set_limit` 의 규칙 `key` 가 선언에 없다 — 400 `unknown_rule`(`fields.rule_key`)."""

    code = "unknown_rule"
    status = 400


class LimitConflict(Conflict):
    """`set_limit` 의 `version` 이 지금 값과 다르다(남이 먼저 바꿈) — 409 `usage_limit_conflict`."""

    code = "usage_limit_conflict"
    status = 409


class UnpricedModel(KitConfigError):
    """비용 hard 규칙이 걸리는 호출을 단가표에 없는 모델로 `reserve` 하려 했다 — 설정 오류.

    상한을 모르는 호출을 한도 없이 통과시키지 않는다. 호출자에게는 HTTP 500 `internal_error`
    (내용은 지우고 운영 알림에 클래스·메시지가 남는다)이고 카운터는 그대로다. 고칠 사람은 배포자다 —
    `USAGE["PRICES"]` 에 그 모델의 단가를 넣는다.
    """
