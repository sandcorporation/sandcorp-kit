"""junit 산출물에서 칸별 시험 수와 느린 시험을 읽어 로그에 남긴다(#150, #151).

    python tools/junit_report.py <junit.xml> [--top N] [--watch 시험이름 ...]

- 시험 수: 수집(총)·통과·건너뜀·실패 — 칸마다 같은 수가 나오는지 전·후로 비교한다.
- 본문 CPU 상위 N 개(`cpu_seconds` — conftest.py) 와 벽시계(`time`, setup·teardown 포함) 상위 N 개.
- `--watch` 로 이름을 준 시험은 상위가 아니어도 값을 적는다(이름의 부분 일치).
출력만 한다 — 기준을 넘겨도 실패시키지 않는다(한도는 conftest.py 의 TEST_CPU_LIMIT).
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    name: str
    wall: float
    cpu: float | None
    outcome: str  # passed | skipped | failed


def read(path: str) -> list[Case]:
    cases: list[Case] = []
    for node in ET.parse(path).getroot().iter("testcase"):
        cpu = next(
            (
                float(p.get("value", "0"))
                for p in node.iter("property")
                if p.get("name") == "cpu_seconds"
            ),
            None,
        )
        outcome = "passed"
        if node.find("skipped") is not None:
            outcome = "skipped"
        elif node.find("failure") is not None or node.find("error") is not None:
            outcome = "failed"
        name = f"{node.get('classname', '')}::{node.get('name', '')}"
        cases.append(Case(name, float(node.get("time", "0")), cpu, outcome))
    return cases


def counts(cases: Sequence[Case]) -> dict[str, int]:
    return {
        "수집": len(cases),
        "통과": sum(c.outcome == "passed" for c in cases),
        "건너뜀": sum(c.outcome == "skipped" for c in cases),
        "실패": sum(c.outcome == "failed" for c in cases),
    }


def render(cases: Sequence[Case], top: int, watch: Sequence[str]) -> str:
    lines = ["시험 수 — " + " · ".join(f"{k} {v}" for k, v in counts(cases).items())]
    wall_total = sum(c.wall for c in cases)
    cpu_total = sum(c.cpu or 0.0 for c in cases)
    lines.append(f"합계 — 벽시계 {wall_total:.1f}초 · 본문 CPU {cpu_total:.1f}초")
    by_cpu = sorted((c for c in cases if c.cpu is not None), key=lambda c: -(c.cpu or 0.0))
    lines.append(f"본문 CPU 상위 {top}")
    lines += [f"  {c.cpu:6.3f}초  {c.name}" for c in by_cpu[:top]]
    lines.append(f"벽시계 상위 {top} (setup·teardown 포함)")
    lines += [f"  {c.wall:6.3f}초  {c.name}" for c in sorted(cases, key=lambda c: -c.wall)[:top]]
    for part in watch:
        hit = [c for c in cases if part in c.name]
        if not hit:
            lines.append(f"지켜볼 시험 {part}: 없음")
        for c in hit:
            cpu = "—" if c.cpu is None else f"{c.cpu:.3f}초"
            lines.append(
                f"지켜볼 시험 {c.name}: 본문 CPU {cpu} · 벽시계 {c.wall:.3f}초 · {c.outcome}"
            )
    return "\n".join(lines)


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("junit")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--watch", nargs="*", default=[])
    args = parser.parse_args(argv)
    print(render(read(args.junit), args.top, args.watch))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
