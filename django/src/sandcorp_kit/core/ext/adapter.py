"""어댑터 기반 클래스·계정 참조·health 결과(M0.1 「Adapter」·「Health」)."""

from __future__ import annotations

import datetime
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar

from sandcorp_kit.core.clock import now


@dataclass(frozen=True, slots=True)
class AccountRef:
    """어댑터가 받는 계정 하나 — (자리, 어댑터, 별칭)과 불변 계정 `ID`. 비밀은 담지 않는다."""

    slot: str
    adapter: str
    alias: str
    id: str


class HealthStatus(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Health:
    status: HealthStatus
    detail: str = ""  # 사람용 한 줄 — 비밀·응답 본문 없음
    checked_at: datetime.datetime = field(default_factory=now)


def status_health(status: int) -> Health:
    """health 읽기 응답의 HTTP 상태 → 결과(`detail` 은 상태 코드만 — 본문 없음).

    2xx `ok`, 429 `degraded`(다음 호출을 미룬다), 그 밖 `down`."""
    if 200 <= status < 300:
        return Health(HealthStatus.OK, f"HTTP {status}")
    if status == 429:
        return Health(HealthStatus.DEGRADED, "HTTP 429")
    return Health(HealthStatus.DOWN, f"HTTP {status}")


class Adapter:
    """구현 기반 클래스(ABC 아님 — `ClassVar` 선언만).

    하위 클래스는 `fake` 를 **반드시** 선언한다(공통 해석 경계 ④가 본다). 어댑터 모듈은 최상위에서
    설정을 읽거나 연결·파일·네트워크를 열지 않는다. 인스턴스는 경계(`slot.resolve`)만 만든다 —
    `tools/check_adapters.py`.
    """

    name: ClassVar[str] = ""
    fake: ClassVar[bool]
    capabilities: ClassVar[frozenset[str]] = frozenset()
    required_options: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, options: Mapping[str, object], *, account: AccountRef) -> None:
        if not _MAKING.get():
            _outside_boundary(type(self))
        self.options: Mapping[str, object] = dict(options)
        self.account = account

    def option(self, key: str, default: str = "") -> str:
        """계정 옵션 하나를 문자열로."""
        value = self.options.get(key, default)
        return default if value is None else str(value)

    def health(self) -> Health:
        """근거 있는 읽기 엔드포인트가 없으면 `unknown`(M0.1 「health」). fake 는 `ok`."""
        return Health(HealthStatus.OK if self.fake else HealthStatus.UNKNOWN)


_MAKING: ContextVar[bool] = ContextVar("sandcorp_kit_adapter_making", default=False)


def make[A: Adapter](cls: type[A], options: Mapping[str, object], *, account: AccountRef) -> A:
    """⑥ — 공통 해석 경계(`boundary`)가 인스턴스를 만드는 유일한 길."""
    token = _MAKING.set(True)
    try:
        return cls(options, account=account)
    finally:
        _MAKING.reset(token)


def _outside_boundary(cls: type[Adapter]) -> None:
    """경계 밖 생성 — 시험(`TESTING`)만 허용한다. `check_adapters` 가 못 잡는 동적 경로의 몫."""
    from sandcorp_kit.core.ext.errors import AdapterOutsideBoundary
    from sandcorp_kit.core.ext.registry import testing

    if not testing():
        name = f"{cls.__module__}.{cls.__qualname__}"
        raise AdapterOutsideBoundary(
            f"어댑터 {name} 를 공통 해석 경계 밖에서 만든다 — slot.resolve"
        )
