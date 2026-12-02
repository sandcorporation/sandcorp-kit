"""`ON_FIRST_FEDERATED_LOGIN` 시험 대역 — 시험 모듈이 아니라 도우미(settings 의 점 경로로 불러오므로
시험 모듈과 같은 모듈 객체여야 상태를 나눈다)."""

from __future__ import annotations

import threading
from collections.abc import Callable

from django.contrib.auth.models import User

from sandcorp_kit.auth.tokens import AccessToken

WAIT = 5


class _Hook:
    """`ON_FIRST_FEDERATED_LOGIN` 대역. 부른 차례대로 `users` 를 내주고(모자라면 마지막),
    장벽이 있으면 모두 모일 때까지 거기서 기다린다. 사용자는 시험이 미리 만든다."""

    def __init__(self) -> None:
        self.users: list[User | None] = []
        self.barrier: threading.Barrier | None = None
        self.before_return: Callable[[User | None], None] | None = None
        self.calls = 0
        self.lock = threading.Lock()


hook = _Hook()


def first_federated(access: AccessToken) -> User | None:
    with hook.lock:
        user = hook.users[min(hook.calls, len(hook.users) - 1)]
        hook.calls += 1
    if hook.barrier is not None:
        hook.barrier.wait(WAIT)
    if hook.before_return is not None:
        hook.before_return(user)
    return user
