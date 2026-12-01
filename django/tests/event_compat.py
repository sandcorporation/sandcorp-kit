"""사건 11개의 호환 벡터 `spec/vectors/core/events/<이름>.json`(M0.2 ⑤ 「옮길 것」).

`recording(*names)` 가 동기 신호를 받아 적는다(보낸 순서, sender·kwargs 의 모양). 시험은
`check(case, seen)` 로 벡터와 대조한다. `KIT_WRITE_EVENT_VECTORS=1` 이면 대조하지 않고 지금
동작을 벡터에 찍는다(옮기기 전 한 번).
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from django.db import models

from tests.vectors import VECTORS as KIT_VECTORS

# 키트에서는 `spec/vectors/`, 납품 묶음(데모)에서는 복사본 `tests/spec_vectors/`.
VECTORS = KIT_VECTORS / "core" / "events"
WRITE = os.environ.get("KIT_WRITE_EVENT_VECTORS") == "1"

SIGNALS = {
    "perm.role.changed": "sandcorp_kit.perm.signals.role_changed",
    "notify.message.sent": "sandcorp_kit.notify.signals.message_sent",
    "notify.message.failed": "sandcorp_kit.notify.signals.message_failed",
    "notify.message.delivered": "sandcorp_kit.notify.signals.message_delivered",
    "jobs.run.failed": "sandcorp_kit.jobs.signals.run_failed",
    "ai.run.completed": "sandcorp_kit.ai.signals.run_completed",
    "ai.proposal.created": "sandcorp_kit.ai.signals.proposal_created",
    "ai.proposal.decided": "sandcorp_kit.ai.signals.proposal_decided",
    "ai.proposal.executed": "sandcorp_kit.ai.signals.proposal_executed",
    "ai.rule.toggled": "sandcorp_kit.ai.signals.rule_toggled",
    "sheets.import.committed": "sandcorp_kit.sheets.signals.import_committed",
}


def describe(value: object) -> str:
    """값의 모양 — 모델 인스턴스는 라벨과 상태, 클래스는 경로, 나머지는 타입 이름."""
    if isinstance(value, type):
        if issubclass(value, models.Model):
            return f"class:{value._meta.label}"
        return f"class:{value.__module__}.{value.__qualname__}"
    if isinstance(value, models.Model):
        status = getattr(value, "status", None)
        return f"model:{value._meta.label}" + (f"[{status}]" if status is not None else "")
    if value is None:
        return "null"
    return type(value).__qualname__


def _signal(name: str) -> Any:
    module, _, attr = SIGNALS[name].rpartition(".")
    return getattr(importlib.import_module(module), attr)


@contextmanager
def recording(*names: str) -> Iterator[list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []
    hooks = []
    for name in names:

        def receive(sender: object, _name: str = name, **kwargs: object) -> None:
            kwargs.pop("signal", None)
            seen.append(
                {
                    "event": _name,
                    "sender": describe(sender),
                    "kwargs": {k: describe(v) for k, v in sorted(kwargs.items())},
                }
            )

        signal = _signal(name)
        signal.connect(receive, weak=False, dispatch_uid=f"compat:{name}")
        hooks.append((signal, name))
    try:
        yield seen
    finally:
        for signal, name in hooks:
            signal.disconnect(dispatch_uid=f"compat:{name}")


def _path(name: str) -> Path:
    return VECTORS / f"{name}.json"


def load(name: str) -> dict[str, Any]:
    return dict(json.loads(_path(name).read_text(encoding="utf-8")))


def check(case: str, seen: list[dict[str, Any]], *names: str) -> None:
    """`names` 마다 그 사건의 신호 목록을 벡터 `cases[case].signals` 와 대조(또는 찍기)."""
    for name in names:
        mine = [{k: v for k, v in s.items() if k != "event"} for s in seen if s["event"] == name]
        if WRITE:
            data: dict[str, Any] = (
                load(name) if _path(name).exists() else {"event": name, "cases": {}}
            )
            data["signal"] = SIGNALS[name]
            data["cases"].setdefault(case, {})["signals"] = mine
            _path(name).write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            continue
        assert mine == load(name)["cases"][case]["signals"], (name, case)
