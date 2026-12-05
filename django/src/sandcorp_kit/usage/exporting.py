"""사용량 내보내기·단가 원천의 인터페이스와 쓰는 쪽(spec/modules/usage.md 「Slot·어댑터」).

- `usage.exporter`(능력 `push`·`pull`): `langfuse` 는 push — `record`·`settle` 이 일 버킷을
  쓴 **같은 트랜잭션**에 Outbox 행(topic `usage.export`)을 쓰고 워커가 보낸다(바깥 실패는
  행의 재시도로 흡수되고
  기록·한도는 막지 않는다). `prometheus` 는 pull — `GET /kit/usage/metrics` 가 버킷 합계를 렌더한다.
- `usage.price_source`: `fetch()` 가 `provider:model`·`model` 이름 → 단가 표를 돌려준다.
- 바인딩이 비어 있으면(암묵 fake) 내보내지 않는다 — 두 Slot 이 비어도 모듈은 뜬다.

어댑터 모듈은 import 하지 않는다(`usage/slots.py` 이름표는 점 경로 문자열).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Protocol

from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Outbox
from sandcorp_kit.core.outbox import Seen
from sandcorp_kit.usage.pricing import Price
from sandcorp_kit.usage.values import Usage

PUSH: Final = "push"
PULL: Final = "pull"
TOPIC: Final = "usage.export"
EXPORTER_KEYS: Final = ("langfuse", "prometheus")
PRICE_SOURCE_KEYS: Final = ("litellm",)

ops_log = logging.getLogger("sandcorp_kit.ops")


@dataclass(frozen=True, slots=True)
class MetricRow:
    """버킷 합계 한 줄 — 주체·날짜는 라벨이 아니다(개수가 크다)."""

    call_type: str
    model: str
    requests: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    cost_usd: Decimal
    unpriced_requests: int


class LlmPriceSource(Protocol):
    def fetch(self) -> dict[str, Price]:
        """원천의 단가 표 — 이름은 `model` 또는 `provider:model`, 단위 USD / 100만 토큰."""


class UsageExporter(Protocol):
    def push(self, event: Mapping[str, object]) -> None:
        """호출 하나(또는 정산 하나)의 사건을 바깥으로 보낸다. 오류는 Outbox 갈래로 올린다."""

    def render(self, rows: Sequence[MetricRow], tenant: str) -> str:
        """버킷 합계를 노출 형식으로 렌더한다(pull)."""


def bound_keys(capability: str) -> list[str]:
    """바인딩이 있고(설정·override) 이 능력을 가진 내보내기 키 — 암묵 fake(빈 자리)는 뺀다."""
    from sandcorp_kit.usage.slots import exporter

    found: list[str] = []
    for key in EXPORTER_KEYS:
        if exporter.describe(key).source != "implicit_fake" and exporter.supports(capability, key):
            found.append(key)
    return found


def emit(
    *,
    kind: str,
    day: date,
    call_type: str,
    model: str,
    subject: str,
    requests: int,
    usage: Usage,
    cost_usd: Decimal | None,
) -> None:
    """push 내보내기마다 Outbox 행 하나 — 바깥 트랜잭션(버킷을 쓴 것)과 같이 커밋·롤백된다."""
    from sandcorp_kit.core import outbox

    keys = bound_keys(PUSH)
    if not keys:
        return
    event = new_ulid()
    payload: dict[str, Any] = {
        "event_id": event,
        "kind": kind,
        "date": day.isoformat(),
        "call_type": call_type,
        "model": model,
        "subject": subject,
        "requests": requests,
        "input_tokens": usage.input,
        "output_tokens": usage.output,
        "cached_tokens": usage.cached,
        "cost_usd": None if cost_usd is None else str(cost_usd),
    }
    for key in keys:
        outbox.enqueue(TOPIC, {**payload, "exporter": key}, idempotency_key=f"{key}:{event}")


class ExportHandler:
    """Outbox 처리기 — 행의 `exporter` 키로 해석해 `push`. 같은 `event_id` 를 다시 보내도 받는 쪽이
    같은 사건으로 본다(Langfuse 는 id 로 멱등)."""

    def send(self, row: Outbox) -> None:
        from sandcorp_kit.usage.slots import exporter

        payload = dict(row.payload)
        exporter.resolve(str(payload["exporter"])).push(payload)

    def lookup(self, row: Outbox) -> Seen:
        return Seen.NOT_FOUND  # 받는 쪽이 id 로 멱등이라 다시 보내도 된다

    def failed(self, row: Outbox, error: str) -> None:
        ops_log.warning(
            "사용량 내보내기를 포기했다 topic=%s key=%s", row.topic, row.idempotency_key
        )
