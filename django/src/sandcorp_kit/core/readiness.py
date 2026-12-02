"""`/readyz` 에 얹는 준비 검사 등록(앱이 자기 검사를 더한다).

검사는 `ok` 면 통과, 그 밖의 문자열은 까닭이고 `/readyz` 가 503 이 된다. 앱 `ready()` 에서
등록한다 — 같은 이름을 다시 등록하면 덮어쓴다(시험 안에서 `ready()` 가 다시 돌아도 멱등).
"""

from collections.abc import Callable

_checks: dict[str, Callable[[], str]] = {}


def register_readiness(name: str, check: Callable[[], str]) -> None:
    _checks[name] = check


def readiness_checks() -> dict[str, Callable[[], str]]:
    return dict(_checks)
