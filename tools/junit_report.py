"""junit 산출물에서 칸별 시험 수와 느린 시험을 읽어 로그에 남긴다(#150, #151).

    python tools/junit_report.py <junit.xml> [--top N] [--step-seconds S] [--deadline 에폭초]
        [--watch 시험이름 ...]

- 시험 수: 수집(총)·통과·건너뜀·실패 — 칸마다 같은 수가 나오는지 전·후로 비교한다.
- 본문 CPU 상위 N 개(`cpu_seconds` — conftest.py) 와 벽시계(`time`, setup·teardown 포함) 상위 N 개.
- 단계 합(setup·call·teardown)과 모듈별 상위 N, 정규화 지표(시험 벽시계 합 ÷ 본문 CPU 합 —
  러너 속도를 지우고 준비·대기의 효율만 본다; `--step-seconds` 로 pytest 단계 시간을 주면
  그것도 나눈다, #192).
- `--watch` 로 이름을 준 시험은 상위가 아니어도 값을 적는다(이름의 부분 일치).
- `--deadline` 은 작업 시작에 정한 시험 마감(`KIT_TEST_DEADLINE`, 시작 + `--deadline-total`초,
  기본 160 — DB 칸은 220). 시험이 끝난 지금이 마감 앞 여유의 마지막 20%(160초면 시작 뒤 128초)에
  들어왔으면 `::warning::` 한 줄을 낸다 — 시험이 마감에 잘리기 전에 느려지는 것을 먼저 보게 한다.
출력만 한다 — 기준을 넘겨도 실패시키지 않는다(한도는 conftest.py 의 TEST_CPU_LIMIT).
"""

from __future__ import annotations

import argparse
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    name: str
    wall: float
    cpu: float | None
    outcome: str  # passed | skipped | failed
    setup: float | None = None  # conftest.py 가 남기는 `setup_seconds`
    call: float | None = None  # `call_seconds`

    @property
    def teardown(self) -> float | None:
        """벽시계(setup+call+teardown) 에서 앞 둘을 뺀 것."""
        if self.setup is None or self.call is None:
            return None
        return max(self.wall - self.setup - self.call, 0.0)

    @property
    def module(self) -> str:
        return self.name.split("::", 1)[0]

    @property
    def folder(self) -> str:
        """시험 폴더 — `tests.<모듈>.test_x` 는 `tests/<모듈>`, 데모는 `example/tests`."""
        parts = self.module.split(".")
        if parts[0] == "tests":
            return f"tests/{parts[1]}" if len(parts) > 2 else "tests"
        return "/".join(parts[:-1]).replace(".", "/") or self.module


def _property(node: ET.Element, name: str) -> float | None:
    return next(
        (float(p.get("value", "0")) for p in node.iter("property") if p.get("name") == name),
        None,
    )


def read(path: str) -> list[Case]:
    cases: list[Case] = []
    for node in ET.parse(path).getroot().iter("testcase"):
        cpu = _property(node, "cpu_seconds")
        outcome = "passed"
        if node.find("skipped") is not None:
            outcome = "skipped"
        elif node.find("failure") is not None or node.find("error") is not None:
            outcome = "failed"
        name = f"{node.get('classname', '')}::{node.get('name', '')}"
        cases.append(
            Case(
                name,
                float(node.get("time", "0")),
                cpu,
                outcome,
                _property(node, "setup_seconds"),
                _property(node, "call_seconds"),
            )
        )
    return cases


def counts(cases: Sequence[Case]) -> dict[str, int]:
    return {
        "수집": len(cases),
        "통과": sum(c.outcome == "passed" for c in cases),
        "건너뜀": sum(c.outcome == "skipped" for c in cases),
        "실패": sum(c.outcome == "failed" for c in cases),
    }


def phases(cases: Sequence[Case]) -> tuple[float, float, float] | None:
    """setup·call·teardown 합(`setup_seconds`·`call_seconds` 를 남긴 시험만). 없으면 None."""
    timed = [c for c in cases if c.setup is not None and c.call is not None]
    if not timed:
        return None
    return (
        sum(c.setup or 0.0 for c in timed),
        sum(c.call or 0.0 for c in timed),
        sum(c.teardown or 0.0 for c in timed),
    )


def by_module(cases: Sequence[Case]) -> list[tuple[str, int, float, float, float, float]]:
    """모듈별 (이름, 시험 수, setup, call, teardown, 본문 CPU) — 벽시계 합 큰 순."""
    table: dict[str, list[float]] = {}
    for c in cases:
        row = table.setdefault(c.module, [0, 0.0, 0.0, 0.0, 0.0])
        row[0] += 1
        row[1] += c.setup or 0.0
        row[2] += c.call if c.call is not None else c.wall
        row[3] += c.teardown or 0.0
        row[4] += c.cpu or 0.0
    rows = [(m, int(r[0]), r[1], r[2], r[3], r[4]) for m, r in table.items()]
    return sorted(rows, key=lambda r: -(r[2] + r[3] + r[4]))


def by_folder(cases: Sequence[Case]) -> list[tuple[str, int, float]]:
    """시험 폴더별 (폴더, 시험 수, 벽시계 합 — setup·teardown 포함) — 시간 큰 순."""
    table: dict[str, list[float]] = {}
    for c in cases:
        row = table.setdefault(c.folder, [0, 0.0])
        row[0] += 1
        row[1] += c.wall
    return sorted(((f, int(r[0]), r[1]) for f, r in table.items()), key=lambda r: -r[2])


def render(
    cases: Sequence[Case],
    top: int,
    watch: Sequence[str],
    step_seconds: float | None = None,
) -> str:
    lines = ["시험 수 — " + " · ".join(f"{k} {v}" for k, v in counts(cases).items())]
    wall_total = sum(c.wall for c in cases)
    cpu_total = sum(c.cpu or 0.0 for c in cases)
    lines.append(f"합계 — 벽시계 {wall_total:.1f}초 · 본문 CPU {cpu_total:.1f}초")
    split = phases(cases)
    if split is not None:
        lines.append(
            f"단계 합 — setup {split[0]:.1f}초 · call {split[1]:.1f}초 · teardown {split[2]:.1f}초"
        )
    if cpu_total > 0:
        norm = f"정규화 — 시험 벽시계 합 ÷ 본문 CPU {wall_total / cpu_total:.2f}"
        if step_seconds:
            norm += f" · pytest 단계 {step_seconds:.0f}초 ÷ 본문 CPU {step_seconds / cpu_total:.2f}"
        lines.append(norm)
    by_cpu = sorted((c for c in cases if c.cpu is not None), key=lambda c: -(c.cpu or 0.0))
    lines.append(f"본문 CPU 상위 {top}")
    lines += [f"  {c.cpu:6.3f}초  {c.name}" for c in by_cpu[:top]]
    lines.append(f"벽시계 상위 {top} (setup·teardown 포함)")
    lines += [f"  {c.wall:6.3f}초  {c.name}" for c in sorted(cases, key=lambda c: -c.wall)[:top]]
    if split is not None:
        lines.append(f"모듈별 상위 {top} (setup · call · teardown · 본문 CPU)")
        lines += [
            f"  {m_setup + m_call + m_tear:6.2f}초 ({m_setup:5.2f} · {m_call:5.2f} ·"
            f" {m_tear:5.2f} · CPU {m_cpu:5.2f}) 시험 {n:4d}  {name}"
            for name, n, m_setup, m_call, m_tear, m_cpu in by_module(cases)[:top]
        ]
    lines.append("폴더별 (벽시계 합 · 시험 수) — 바뀐 모듈만 도는 PR 은 그 폴더들의 합만 돈다")
    lines += [f"  {wall:7.2f}초  시험 {n:4d}  {folder}" for folder, n, wall in by_folder(cases)]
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


DEADLINE_SECONDS = 160.0  # 작업 시작부터 시험 마감까지(워크플로의 `+ 160` 과 같다)
MARGIN_SHARE = 0.2  # 마감 앞 여유 — 시작 뒤 이 몫을 남기고 끝나야 한다


def deadline_warning(
    deadline: float,
    now: float,
    total: float = DEADLINE_SECONDS,
    share: float = MARGIN_SHARE,
) -> str | None:
    """시험이 끝난 시각 `now` 가 마감 `deadline`(에폭초) 여유의 마지막 `share` 안이면 경고 한 줄."""
    started = deadline - total
    limit = total * (1 - share)
    elapsed = now - started
    if elapsed <= limit:
        return None
    return (
        f"::warning::시험이 작업 시작 뒤 {elapsed:.0f}초에 끝났다 — 마감 {total:.0f}초 앞 여유의 "
        f"마지막 {share:.0%}(시작 뒤 {limit:.0f}초) 안이다. 느린 시험을 먼저 줄인다"
        "(마감·잡 한도는 올리지 않는다)"
    )


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("junit")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--step-seconds", type=float, default=None)
    parser.add_argument("--deadline", type=float, default=None)
    parser.add_argument("--deadline-total", type=float, default=DEADLINE_SECONDS)
    parser.add_argument("--watch", nargs="*", default=[])
    args = parser.parse_args(argv)
    print(render(read(args.junit), args.top, args.watch, args.step_seconds))
    if args.deadline is not None:
        warning = deadline_warning(args.deadline, time.time(), args.deadline_total)
        if warning:
            print(warning)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
