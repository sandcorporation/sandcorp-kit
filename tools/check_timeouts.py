"""워크플로 작업 시간 상한 검사 — 모든 job 에 `timeout-minutes` 가 있고 10분(정수) 이하인가.

    python tools/check_timeouts.py [워크플로 폴더]     (기본 .github/workflows)

PR 검사의 작업 하나는 10분 안에 끝나야 한다(#151, 대표 결정 12-05).
작업이 10분을 넘으면 GitHub 이 취소해 실패가 된다.
새로 생기는 작업(예: Spring 칸)도 이 검사가 잡는다 — `timeout-minutes` 가 없거나 10 을 넘으면 실패.
재사용 워크플로를 부르는 job(`uses:`)은 `timeout-minutes` 를 둘 수 없어 넘어간다(부른 파일의 몫).

  T000  job 을 하나도 찾지 못했다(읽는 쪽이 틀렸을 수 있다 — 통과로 치지 않는다)
  T001  `timeout-minutes` 가 없다(기본 360분이 된다)
  T002  `timeout-minutes` 가 정수가 아니다(표현식·소수) — 값을 읽을 수 없다
  T003  `timeout-minutes` 가 상한을 넘는다
  T004  job 을 읽을 수 없다(여러 줄 흐름 꼴·별칭)
  T005  시험 마감이 한 곳(`env.KIT_DEADLINE_SECS`)에서 정해지지 않았다 —
        `KIT_TEST_DEADLINE` 줄에 숫자가 박혔거나 그 env 가 없다
  T006  `KIT_DEADLINE_SECS` 가 가장 짧은 작업 한도 − 20초보다 크다

상한은 기본 10분(잡 한도는 멈춘 잡만 끊는 안전선이다 — 시간으로 시험을 판정하지
않는다). 태그 빌드(release.yml)는 PR 검사가 아니라 `_LIMITS` 에 파일별로 적는다.
예외 목록은 두지 않는다. matrix 칸은
`timeout-minutes: ${{ matrix.<키> == '<값>' && 10 || 10 }}` 꼴로도 읽는다.
외부 의존성 없이 YAML 의 들여쓰기만 읽는다(`jobs:` 아래 첫 칸이 job, 그 아래 첫 칸이 키).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_LIMIT = 10
# PR 검사가 아닌 워크플로의 파일별 상한(분). 이 표에 없는 파일은 모두 DEFAULT_LIMIT.
_LIMITS = {"release.yml": 15}

_ARM = r"matrix\.([A-Za-z0-9_-]+)\s*==\s*'([^']+)'\s*&&\s*(\d+)\s*\|\|\s*"
_CELL = re.compile(r"\$\{\{\s*((?:" + _ARM + r")+)(?P<lo>\d+)\s*\}\}")
_CELL_ARM = re.compile(_ARM)

DEADLINE_MARGIN = 20  # 초 — 마감은 작업 한도보다 이만큼 앞서야 junit·느린 시험 목록을 남긴다
_DEADLINE_USE = re.compile(r"KIT_TEST_DEADLINE=\$\(\(\s*\$\(date \+%s\)\s*\+\s*(\S+?)\s*\)\)")
_DEADLINE_ENV = re.compile(r"^\s*KIT_DEADLINE_SECS:\s*[\"']?(\d+)[\"']?\s*(?:#.*)?$", re.M)

_ENTRY = re.compile(r"""^["']?([A-Za-z0-9_-]+)["']?:\s*(.*)$""")
_COMMENT = re.compile(r"\s+#.*$")


@dataclass(frozen=True)
class Violation:
    file: str
    job: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.file}: {self.job}: {self.code} {self.message}"


def _split_flow(body: str) -> list[str] | None:
    """`a: 1, b: ${{ f(x, y) }}` 를 괄호·따옴표 밖의 쉼표로 자른다. 닫히지 않으면 None."""
    parts: list[str] = []
    depth, quote, cur = 0, "", ""
    for ch in body:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
            continue
        cur += ch
    parts.append(cur)
    return parts if depth == 0 and not quote else None


def _jobs(text: str) -> Iterator[tuple[str, dict[str, str]]]:
    """`jobs:` 아래 job 마다 (이름, 그 아래 첫 들여쓰기 칸의 키→값 한 줄). 너비는 따지지 않는다.

    `job: {runs-on: x, timeout-minutes: 3}` 꼴(한 줄 흐름)도 읽는다. 여러 줄 흐름은 읽을 수 없어
    `"<unreadable>"` 키를 단다(T004).
    """
    in_jobs = False
    job_indent: int | None = None
    key_indent: int | None = None
    name: str | None = None
    keys: dict[str, str] = {}
    for raw in text.splitlines():
        line = _COMMENT.sub("", raw).rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:  # 최상위 키
            if name is not None:
                yield name, keys
            name, keys, job_indent, key_indent = None, {}, None, None
            in_jobs = line.startswith("jobs:")
            continue
        if not in_jobs:
            continue
        if job_indent is None:
            job_indent = indent
        entry = _ENTRY.match(line.lstrip())
        if indent == job_indent:
            if name is not None:
                yield name, keys
            name, keys, key_indent = (entry.group(1) if entry else line.strip()), {}, None
            rest = entry.group(2) if entry else ""
            if rest.startswith("{"):  # 한 줄 흐름 꼴
                parts = _split_flow(rest[1:-1]) if rest.endswith("}") else None
                if parts is None:
                    keys["<unreadable>"] = rest
                else:
                    for part in parts:
                        flow = _ENTRY.match(part.strip())
                        if flow:
                            keys.setdefault(flow.group(1), flow.group(2).strip())
            elif rest:  # `job: *anchor` 같은 값 — 읽을 수 없다
                keys["<unreadable>"] = rest
        elif indent > job_indent and name is not None:
            if key_indent is None:
                key_indent = indent
            if indent == key_indent and entry:
                keys.setdefault(entry.group(1), entry.group(2).strip())
    if name is not None:
        yield name, keys


def check_text(file: str, text: str) -> list[Violation]:
    limit = _LIMITS.get(file, DEFAULT_LIMIT)
    found: list[Violation] = []
    count = 0
    minutes: list[int] = []
    for job, keys in _jobs(text):
        count += 1
        if "<unreadable>" in keys:
            found.append(
                Violation(file, job, "T004", f"job 을 읽을 수 없다: {keys['<unreadable>']}")
            )
            continue
        if "uses" in keys:  # 재사용 워크플로 호출 — 시간 상한은 부른 쪽 파일의 몫
            continue
        raw = keys.get("timeout-minutes")
        if raw is None:
            found.append(Violation(file, job, "T001", f"timeout-minutes 가 없다(상한 {limit}분)"))
            continue
        value = raw.strip("\"'")
        minutes += [int(n) for n in re.findall(r"\d+", value)]
        cell = _CELL.fullmatch(value)
        if cell:  # matrix 칸별 값: 적힌 칸만 `hi`, 나머지는 마지막 값 `lo`
            arms = [
                (m.group(1), m.group(2), int(m.group(3))) for m in _CELL_ARM.finditer(cell.group(1))
            ]
            lo = int(cell.group("lo"))
            bad = [f"{key}={val}: {limit}분" for key, val, hi in arms if hi > limit]
            if bad or lo > limit:
                found.append(
                    Violation(
                        file,
                        job,
                        "T003",
                        f"timeout-minutes {raw} 가 상한을 넘는다"
                        f"({', '.join(bad)}, 나머지 {limit}분)",
                    )
                )
        elif not re.fullmatch(r"\d+", value):
            found.append(Violation(file, job, "T002", f"timeout-minutes 를 읽을 수 없다: {raw}"))
        else:
            allowed = limit
            if int(value) > allowed:
                found.append(
                    Violation(
                        file, job, "T003", f"timeout-minutes {raw} 가 상한 {allowed}분을 넘는다"
                    )
                )
    found += _check_deadline(file, text, minutes)
    if count == 0:  # 한 job 도 못 읽으면 검사가 아무것도 안 본 것이다 — 통과로 치지 않는다
        found.append(Violation(file, "-", "T000", "job 을 하나도 찾지 못했다"))
    return found


def _check_deadline(file: str, text: str, minutes: list[int]) -> list[Violation]:
    """`KIT_TEST_DEADLINE` 를 쓰는 파일은 마감 초를 `env.KIT_DEADLINE_SECS` 한 곳에서만 정하고,
    그 값이 가장 짧은 작업 한도 − 20초 이하여야 한다."""
    uses = _DEADLINE_USE.findall(text)
    if not uses and "KIT_TEST_DEADLINE" not in text:
        return []
    found: list[Violation] = []
    if any(u != "KIT_DEADLINE_SECS" for u in uses) or not uses:
        found.append(
            Violation(
                file,
                "-",
                "T005",
                "KIT_TEST_DEADLINE 의 초를 숫자로 적지 말고 KIT_DEADLINE_SECS 로 쓴다",
            )
        )
    env = _DEADLINE_ENV.search(text)
    if env is None:
        found.append(Violation(file, "-", "T005", "env.KIT_DEADLINE_SECS(정수)가 없다"))
    elif minutes and int(env.group(1)) > min(minutes) * 60 - DEADLINE_MARGIN:
        found.append(
            Violation(
                file,
                "-",
                "T006",
                f"KIT_DEADLINE_SECS {env.group(1)} 가 작업 한도 {min(minutes)}분"
                f" − {DEADLINE_MARGIN}초보다 크다",
            )
        )
    return found


def check_dir(folder: Path) -> list[Violation]:
    found: list[Violation] = []
    for path in sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")]):
        found += check_text(path.name, path.read_text(encoding="utf-8"))
    return found


def main(argv: Sequence[str]) -> int:
    folder = Path(argv[0]) if argv else Path(__file__).resolve().parent.parent / ".github/workflows"
    found = check_dir(folder)
    for violation in found:
        print(violation)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
