"""사건 11개의 호환 벡터 `spec/vectors/core/events/<이름>.json`(M0.2 ⑤ 「옮길 것」).

`recording(*names)` 가 동기 신호를 받아 적는다(보낸 순서, sender·kwargs 의 모양). 같은 동안
사건마다 시험 구독 그룹 `t.compat` 을 더하고 그 그룹의 `core.event` Outbox 행(봉투)을 쓴 차례대로
적는다(봉투 모양 — 테넌트 null 여부·aggregate 모델·payload 키와 값 타입·actor 종류). 시험은
`check(case, seen)` 로 벡터의 `signals`·`envelopes` 와 대조한다. `KIT_WRITE_EVENT_VECTORS=1`
이면 대조하지 않고 지금 동작을 벡터에 찍는다(옮기기 전 한 번).
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from django.db import models

from sandcorp_kit.core import events, outbox
from sandcorp_kit.core.events import EnvelopeJson, EventEnvelope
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


GROUP = "t.compat"


def _ignore(envelope: EventEnvelope) -> None:
    """시험 구독자 — 배달은 이 도구의 몫이 아니다(봉투만 본다)."""


def envelope_shape(envelope: EventEnvelope) -> dict[str, Any]:
    aggregate = envelope.aggregate
    return {
        "tenant": "null" if envelope.tenant_id is None else "tenant",
        "aggregate": None if aggregate is None else aggregate.rpartition(":")[0],
        "payload": {k: describe(v) for k, v in sorted(envelope.payload.items())},
        "actor": None if envelope.actor is None else envelope.actor["kind"],
    }


@contextmanager
def recording(*names: str) -> Iterator[list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []
    layer = events.SUBSCRIBERS.override({})
    layer.__enter__()
    for name in names:
        if (name, GROUP) not in events.SUBSCRIBERS:
            events.subscriber(name, group=GROUP)(_ignore)
    enqueue = outbox.enqueue

    def spy(topic: str, payload: Any, **kwargs: Any) -> Any:
        if topic == events.TOPIC and payload.get("group") == GROUP:
            envelope = EventEnvelope.from_json(cast(EnvelopeJson, payload["envelope"]))
            if envelope.name in names:
                seen.append({"event": envelope.name, "envelope": envelope_shape(envelope)})
        return enqueue(topic, payload, **kwargs)

    outbox.enqueue = spy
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
        outbox.enqueue = enqueue
        for signal, name in hooks:
            signal.disconnect(dispatch_uid=f"compat:{name}")
        layer.__exit__(None, None, None)


def _path(name: str) -> Path:
    return VECTORS / f"{name}.json"


def load(name: str) -> dict[str, Any]:
    return dict(json.loads(_path(name).read_text(encoding="utf-8")))


def check(case: str, seen: list[dict[str, Any]], *names: str) -> None:
    """`names` 마다 그 사건의 신호·봉투 목록을 벡터 `cases[case]` 의 `signals`·`envelopes` 와
    대조(또는 찍기). 신호와 봉투는 한 emit 에 하나씩 — 수가 같아야 한다."""
    for name in names:
        mine = [
            {k: v for k, v in s.items() if k != "event"}
            for s in seen
            if s["event"] == name and "envelope" not in s
        ]
        shapes = [s["envelope"] for s in seen if s["event"] == name and "envelope" in s]
        assert len(shapes) == len(mine), (name, case, "신호 수 ≠ 봉투 수")
        if WRITE:
            data: dict[str, Any] = (
                load(name) if _path(name).exists() else {"event": name, "cases": {}}
            )
            data["signal"] = SIGNALS[name]
            data["cases"].setdefault(case, {})["signals"] = mine
            data["cases"][case]["envelopes"] = shapes
            _path(name).write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            continue
        expected = load(name)["cases"][case]
        assert mine == expected["signals"], (name, case)
        assert shapes == expected["envelopes"], (name, case, "봉투")


def order(seen: list[dict[str, Any]]) -> list[str]:
    """봉투(Outbox 행)를 쓴 차례의 사건 이름."""
    return [s["event"] for s in seen if "envelope" in s]
