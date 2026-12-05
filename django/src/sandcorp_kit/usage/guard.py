"""뷰·도구 데코레이터 `@usage_limited(call_type, subject=, keys=)`(spec/modules/usage.md 「입구」).

`entry=http` 요청 수 규칙(`call_types` 가 `call_type` 에 맞는 것)에 1 을 올리고, 넘으면
`UsageLimitExceeded`(429 + `Retry-After`; MCP 도구는 `isError` 결과 `usage_limit_exceeded`)를
낸다 — 감싼 함수는 부르지 않는다. 이 입구는 `entry=http` 규칙만 소비하고 그 규칙은 다른
입구(`record`·`check`)에서 다시 세지 않는다. 경로 표(`UsageGuardMiddleware`)에 없는 뷰·도구용이다
(같은 경로를 둘 다로 세면 두 번 센다).

`subject` 와 `keys` 는 감싼 함수의 인자(`*args, **kwargs`)에서 값을 꺼내는 함수다. 생략하면 인자에서
요청(`HttpRequest`·`ToolContext.request`)과 주체(`request_principal`·`ToolContext.principal`)를
찾아 `subject` 는 `kind:id`, `keys` 의 문자열 출처(`ip`·`user`·`header:<이름>`)는
그 요청에서 읽는다.
`key:<이름>` 규칙의 키 값이 빠지면 `LimitKeyMissing`(닫힘).

권한 검사(`require_scope`)보다 **안쪽**에 둔다 — 권한 없는 호출이 한도를 쓰지 않게.
동기 함수만 감싼다(DB 쓰기가 있다).
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Mapping

from django.http import HttpRequest

from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.tenancy import request_principal
from sandcorp_kit.usage import counters
from sandcorp_kit.usage.routes import key_value, subject_of
from sandcorp_kit.usage.rules import ENTRY_HTTP

type Reader = Callable[..., str]
type Source = str | Reader


def _request_in(args: tuple[object, ...]) -> HttpRequest | None:
    for arg in args:
        if isinstance(arg, HttpRequest):
            return arg
        request = getattr(arg, "request", None)
        if isinstance(request, HttpRequest):
            return request
    return None


def _principal_in(args: tuple[object, ...]) -> Principal | None:
    for arg in args:
        if isinstance(arg, HttpRequest):
            return request_principal(arg)
        principal = getattr(arg, "principal", None)
        if isinstance(principal, Principal):
            return principal
    return None


def usage_limited[**P, R](
    call_type: str,
    *,
    subject: Reader | None = None,
    keys: Mapping[str, Source] | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        if inspect.iscoroutinefunction(func):
            raise TypeError("usage_limited 는 동기 뷰·도구만 감싼다")

        @functools.wraps(func)
        def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
            who = (
                subject(*args, **kwargs) if subject is not None else subject_of(_principal_in(args))
            )
            values: dict[str, str] = {}
            request = _request_in(args)
            for name, source in (keys or {}).items():
                if callable(source):
                    value = source(*args, **kwargs)
                else:
                    value = "" if request is None else key_value(source, request)
                if value:
                    values[name] = value
            counters.consume(ENTRY_HTTP, call_type, subject=who, keys=values)
            return func(*args, **kwargs)

        return guarded

    return decorate
