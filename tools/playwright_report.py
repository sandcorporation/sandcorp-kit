"""Playwright JSON 보고서에서 프로젝트별·spec 별 시간 합을 읽어 PR 요약에 남긴다(#192 사슬 1).

    python tools/playwright_report.py <report.json> [--top N]

- 프로젝트(타입 다섯 × 시각·시나리오)별 시험 수·시간 합, spec 파일별 합 상위 N, 전체 합.
- 출력만 한다(마크다운) — 기준을 넘겨도 실패시키지 않는다. 웹 칸의 어느 토막이 긴지 보는 용도다.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Row:
    project: str
    file: str
    title: str
    seconds: float
    status: str


def _walk(suite: dict[str, Any], file: str) -> Iterator[Row]:
    file = str(suite.get("file") or file)
    for spec in suite.get("specs", []):
        for test in spec.get("tests", []):
            results = test.get("results", [])
            yield Row(
                project=str(test.get("projectName", "")),
                file=str(spec.get("file") or file),
                title=str(spec.get("title", "")),
                seconds=sum(float(r.get("duration", 0)) for r in results) / 1000.0,
                status=str(test.get("status", "")),
            )
    for child in suite.get("suites", []):
        yield from _walk(child, file)


def read(path: Path) -> tuple[list[Row], float]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = [row for suite in data.get("suites", []) for row in _walk(suite, "")]
    return rows, float(data.get("stats", {}).get("duration", 0)) / 1000.0


def render(rows: Sequence[Row], total_seconds: float, top: int = 10) -> str:
    by_project: dict[str, list[float]] = defaultdict(list)
    by_file: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        by_project[row.project].append(row.seconds)
        by_file[row.file].append(row.seconds)
    lines = [
        f"### Playwright 시간 — 시험 {len(rows)}건 · 합 {sum(r.seconds for r in rows):.1f}초"
        f" · 전체 {total_seconds:.1f}초",
        "",
        "| 프로젝트 | 시험 | 합(초) |",
        "|---|---|---|",
    ]
    for name, secs in sorted(by_project.items()):
        lines.append(f"| {name} | {len(secs)} | {sum(secs):.1f} |")
    lines += ["", f"| spec 상위 {top} | 시험 | 합(초) |", "|---|---|---|"]
    for name, secs in sorted(by_file.items(), key=lambda kv: -sum(kv[1]))[:top]:
        lines.append(f"| {name} | {len(secs)} | {sum(secs):.1f} |")
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("report", type=Path)
    parser.add_argument("--top", type=int, default=10)
    args = parser.parse_args(argv)
    rows, total = read(args.report)
    print(render(rows, total, args.top))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
