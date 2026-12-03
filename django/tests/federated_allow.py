"""`ALLOW_FEDERATED_USER` 시험 대역 — settings 의 점 경로로 불러오므로 시험 모듈이 아닌 도우미."""

from __future__ import annotations

from sandcorp_kit.auth.tokens import AccessToken

ALLOW = "tests.federated_allow.allow_federated"


class _Gate:
    """`answer` 를 돌려주거나(예외 객체면 던진다), 부른 `sub` 를 `seen` 에 남긴다."""

    def __init__(self) -> None:
        self.answer: object = True
        self.seen: list[str] = []

    def reset(self) -> None:
        self.answer = True
        self.seen = []


gate = _Gate()


def allow_federated(access: AccessToken) -> object:
    gate.seen.append(access.sub)
    if isinstance(gate.answer, BaseException):
        raise gate.answer
    return gate.answer
