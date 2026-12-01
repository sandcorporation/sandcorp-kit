"""객체 규칙 — `@rule` 짝 등록(spec/modules/perm.md 「객체 규칙」).

규칙 하나는 같은 뜻의 두 함수 짝이다.

- `test(principal, obj) -> bool` — 한 객체를 판단(`check`·`require`).
- `filter(principal, qs) -> qs` — 같은 판단을 쿼리로(`perm.check.filter`).

짝 중 하나가 없으면 등록할 때 `ImproperlyConfigured`. 같은 (스코프, 모델)에 규칙이 여럿이면
모두 통과해야 한다(AND). 규칙은 스코프 검사를 통과한 뒤에만 불린다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured
from django.db import models

from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import is_scope


@dataclass(frozen=True, slots=True)
class Rule[M: models.Model]:
    name: str
    scope: str
    model: type[M]
    test: Callable[[Principal, M], bool]
    filter: Callable[[Principal, models.QuerySet[M]], models.QuerySet[M]]


_RULES: dict[tuple[str, type[models.Model]], list[Rule[models.Model]]] = {}


def rule[M: models.Model, B](scope: str, model: type[M]) -> Callable[[type[B]], type[B]]:
    """클래스 데코레이터. 클래스는 정적 메서드 `test`·`filter` 둘을 가진다.

    ```python
    @rule("booking.update", Booking)
    class OwnCourseOnly:
        @staticmethod
        def test(principal, booking): ...
        @staticmethod
        def filter(principal, qs): ...
    ```
    """
    if not is_scope(scope):
        raise ImproperlyConfigured(f"rule: 구체 스코프가 아니다: {scope!r}")

    def register(body: type[B]) -> type[B]:
        test = getattr(body, "test", None)
        query = getattr(body, "filter", None)
        missing = [n for n, f in (("test", test), ("filter", query)) if not callable(f)]
        if missing:
            raise ImproperlyConfigured(
                f"rule {body.__qualname__}: 짝이 없다 — {', '.join(missing)} 가 필요하다"
            )
        entry: Rule[M] = Rule(body.__qualname__, scope, model, test, query)  # type: ignore[arg-type]
        bucket = _RULES.setdefault((scope, model), [])
        bucket[:] = [r for r in bucket if r.name != entry.name]  # 다시 불러도(재적재) 한 번만
        bucket.append(entry)  # type: ignore[arg-type]
        return body

    return register


def rules_for[M: models.Model](scope: str, model: type[M]) -> list[Rule[M]]:
    """(스코프, 모델)에 걸린 규칙. 프록시·상속 모델은 구체 모델로 찾는다."""
    found = _RULES.get((scope, model)) or _RULES.get((scope, model._meta.concrete_model), [])  # type: ignore[arg-type]
    return found  # type: ignore[return-value]


def unregister(scope: str, model: type[models.Model], name: str) -> None:
    """시험 도우미 — 등록한 규칙 하나를 뺀다."""
    bucket = _RULES.get((scope, model), [])
    bucket[:] = [r for r in bucket if r.name != name]
