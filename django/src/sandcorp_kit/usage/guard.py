"""뷰·도구 데코레이터 `@usage_limited(call_type)`(spec/modules/usage.md 「입구」).

`entry=http` 요청 수 규칙(`call_types` 가 `call_type` 에 맞는 것)에 1 을 올리고, 넘으면
`UsageLimitExceeded`(429 + `Retry-After`; MCP 도구는 `isError` 결과 `usage_limit_exceeded`)를
낸다 — 감싼 함수는 부르지 않는다. 이 입구는 `entry=http` 규칙만 소비하고 그 규칙은 다른
입구(`record`·`check`)에서 다시 세지 않는다.

권한 검사(`require_scope`)보다 **안쪽**에 둔다 — 권한 없는 호출이 한도를 쓰지 않게.
동기 함수만 감싼다(DB 쓰기가 있다).
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable

from sandcorp_kit.usage import counters
from sandcorp_kit.usage.rules import ENTRY_HTTP


def usage_limited[**P, R](call_type: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        if inspect.iscoroutinefunction(func):
            raise TypeError("usage_limited 는 동기 뷰·도구만 감싼다")

        @functools.wraps(func)
        def guarded(*args: P.args, **kwargs: P.kwargs) -> R:
            counters.consume(ENTRY_HTTP, call_type)
            return func(*args, **kwargs)

        return guarded

    return decorate
