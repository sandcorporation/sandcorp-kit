"""구독자 배달 표지와 효과 입구 가드(design.md M0.2 ⑤ 「구독자 효과」).

배달(`core.event` 처리기)이 표지를 세우고, 효과 입구(전송기 `fetch`·`channel_for`·`provider`·
키트 채널 `send`·제공자 `complete`·`GuardedBackend.send_messages`)가 `guard_effect` 로 표지를
본다. 표지가 서 있으면 `SubscriberSideEffect`(설정 오류 → 워커가 `dead` + 알림).

이 모듈은 모델·Outbox 를 import 하지 않는다 — 효과 입구 모듈이 순환 없이 부른다.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from sandcorp_kit.core.errors import KitConfigError


class SubscriberSideEffect(KitConfigError):
    """구독자 배달 중의 직접 효과(전송기·채널·제공자·메일). 구독자는 DB 쓰기와 `follow_up` 만."""


@dataclass(frozen=True)
class Delivery:
    group: str
    key: str


_delivering: ContextVar[Delivery | None] = ContextVar("sandcorp_kit_delivering", default=None)


def current_delivery() -> Delivery | None:
    return _delivering.get()


@contextmanager
def delivering(group: str, key: str) -> Iterator[None]:
    """구독자 호출을 감싼다 — 안에서는 효과 입구가 막힌다."""
    token = _delivering.set(Delivery(group, key))
    try:
        yield
    finally:
        _delivering.reset(token)


def guard_effect(what: str) -> None:
    """효과 입구가 부른다 — 구독자 배달 중이면 `SubscriberSideEffect`, 밖이면 아무것도 안 한다."""
    delivery = _delivering.get()
    if delivery is not None:
        raise SubscriberSideEffect(
            f"구독자 {delivery.group} 의 직접 효과({what}) — 구독자는 DB 쓰기와 follow_up 만 한다"
        )
