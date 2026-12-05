"""Prometheus 내보내기(pull) — `GET /kit/usage/metrics` 가 버킷 합계를 노출 형식으로 렌더한다.

프로세스 안 카운터에 기대지 않는다(합계는 요청마다 DB 에서 읽으므로 여러 프로세스에서도 맞다).
라벨은 `tenant`·`call_type`·`model` 뿐이다 — 주체·날짜는 개수가 커서 넣지 않는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from sandcorp_kit.usage.exporter_base import ExporterBase
from sandcorp_kit.usage.exporting import PULL, MetricRow

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

_FAMILIES = (
    ("kit_usage_requests_total", "requests", "호출 수"),
    ("kit_usage_input_tokens_total", "input_tokens", "입력 토큰"),
    ("kit_usage_output_tokens_total", "output_tokens", "출력 토큰"),
    ("kit_usage_cached_tokens_total", "cached_tokens", "캐시에서 읽은 입력 토큰"),
    ("kit_usage_cost_usd_total", "cost_usd", "비용(USD)"),
    (
        "kit_usage_unpriced_requests_total",
        "unpriced_requests",
        "단가를 몰라 비용을 더하지 못한 호출",
    ),
)


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_text(rows: Sequence[MetricRow], tenant: str) -> str:
    lines: list[str] = []
    for name, attr, text in _FAMILIES:
        lines += [f"# HELP {name} {text}", f"# TYPE {name} counter"]
        for row in rows:
            labels = (
                f'tenant="{_label(tenant)}",call_type="{_label(row.call_type)}",'
                f'model="{_label(row.model)}"'
            )
            lines.append(f"{name}{{{labels}}} {getattr(row, attr)}")
    return "\n".join(lines) + "\n"


class PrometheusExporter(ExporterBase):
    name: ClassVar[str] = "prometheus"
    fake: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[str]] = frozenset({PULL})

    def render(self, rows: Sequence[MetricRow], tenant: str) -> str:
        return render_text(rows, tenant)
