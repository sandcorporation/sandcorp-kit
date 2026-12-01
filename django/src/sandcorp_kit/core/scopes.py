"""스코프 문법과 비교(spec/modules/perm.md 「스코프 문법」).

스코프는 `<자원>.<동작>`(예: `booking.read`)이고 자원·동작은 소문자 `[a-z_]+` 다.
가진 쪽(역할·토큰)은 와일드카드 `<자원>.*`·`*` 를 쓸 수 있다. 요구하는 쪽은 언제나 구체 스코프다.
`Principal.scopes` 는 와일드카드를 그대로 담는다 — 비교는 이 모듈로만 한다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

ALL = "*"
_PATTERN = re.compile(r"[a-z_]+\.(?:[a-z_]+|\*)")
_CONCRETE = re.compile(r"[a-z_]+\.[a-z_]+")


def is_pattern(value: str) -> bool:
    """가진 쪽에 둘 수 있는 값인가(구체 스코프·`<자원>.*`·`*`)."""
    return value == ALL or _PATTERN.fullmatch(value) is not None


def is_scope(value: str) -> bool:
    """요구하는 쪽의 구체 스코프인가."""
    return _CONCRETE.fullmatch(value) is not None


def invalid_patterns(values: Iterable[str]) -> list[str]:
    return sorted({v for v in values if not is_pattern(v)})


def _covers(held: str, wanted: str) -> bool:
    if held in (ALL, wanted):
        return True
    return held.endswith(".*") and wanted != ALL and wanted.startswith(held[:-1])


def covers(held: Iterable[str], wanted: str) -> bool:
    """가진 패턴들이 `wanted`(구체 스코프 또는 패턴)를 모두 덮나."""
    return any(_covers(h, wanted) for h in held)


def has_scope(held: Iterable[str], scope: str) -> bool:
    """`scope`(구체 스코프)를 가졌나. 틀린 문법이면 `ValueError` — 요구 쪽 실수를 감추지 않는다."""
    if not is_scope(scope):
        raise ValueError(f"구체 스코프가 아니다: {scope!r}")
    return covers(held, scope)


def covers_all(held: Iterable[str], wanted: Iterable[str]) -> bool:
    """위임 상한: `wanted` 의 모든 패턴이 `held` 의 부분집합인가."""
    held = tuple(held)
    return all(covers(held, w) for w in wanted)


def normalize(patterns: Iterable[str]) -> frozenset[str]:
    """다른 패턴이 덮는 패턴을 뺀다(`{"booking.*", "booking.read"}` → `{"booking.*"}`)."""
    items = set(patterns)
    return frozenset(p for p in items if not any(q != p and _covers(q, p) for q in items))


def intersect(a: Iterable[str], b: Iterable[str]) -> frozenset[str]:
    """두 패턴 집합 모두가 가진 스코프(위임: 토큰 스코프 ∩ 역할 스코프)."""
    left, right = tuple(a), tuple(b)
    met: set[str] = set()
    for x in left:
        for y in right:
            if _covers(x, y):
                met.add(y)
            elif _covers(y, x):
                met.add(x)
    return normalize(met)
