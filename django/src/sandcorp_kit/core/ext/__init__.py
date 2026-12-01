"""코어 확장 — Slot·Slots·Adapter·Registry(M0.1, 대표 결정 D6).

표준 라이브러리와 Django(와 키트 코어)만 import 한다 — extras 는 어댑터 모듈 안에서만.
"""

from sandcorp_kit.core.ext.adapter import (
    AccountRef,
    Adapter,
    Health,
    HealthStatus,
    status_health,
)
from sandcorp_kit.core.ext.errors import (
    AdapterImportError,
    AdapterMismatch,
    AdapterOutsideBoundary,
    DemoModeViolation,
    FakeNotAllowed,
    RegistryConflict,
    SlotEmpty,
    SlotMisconfigured,
    TestingOnly,
    UnknownAccount,
    UnknownAdapter,
    UnknownKey,
    UnknownSlot,
)
from sandcorp_kit.core.ext.registry import Registry, registries
from sandcorp_kit.core.ext.slot import SAME_NAME, Binding, Slot, Slots, all_slots

__all__ = [
    "SAME_NAME",
    "AccountRef",
    "Adapter",
    "AdapterImportError",
    "AdapterMismatch",
    "AdapterOutsideBoundary",
    "Binding",
    "DemoModeViolation",
    "FakeNotAllowed",
    "Health",
    "HealthStatus",
    "Registry",
    "RegistryConflict",
    "Slot",
    "SlotEmpty",
    "SlotMisconfigured",
    "Slots",
    "TestingOnly",
    "UnknownAccount",
    "UnknownAdapter",
    "UnknownKey",
    "UnknownSlot",
    "all_slots",
    "registries",
    "status_health",
]
