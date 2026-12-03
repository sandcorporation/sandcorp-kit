"""워크플로 작업 시간 상한 검사 — 모든 job 에 `timeout-minutes` 가 있고 3분(정수) 이하인가.

    python tools/check_timeouts.py [워크플로 폴더]     (기본 .github/workflows)

PR 검사의 작업 하나는 3분 안에 끝나야 한다(#151). 작업이 3분을 넘으면 GitHub 이 취소해 실패가 된다.
새로 생기는 작업(예: Spring 칸)도 이 검사가 잡는다 — `timeout-minutes` 가 없거나 3 을 넘으면 실패.
재사용 워크플로를 부르는 job(`uses:`)은 `timeout-minutes` 를 둘 수 없어 넘어간다(부른 파일의 몫).

  T000  job 을 하나도 찾지 못했다(읽는 쪽이 틀렸을 수 있다 — 통과로 치지 않는다)
  T001  `timeout-minutes` 가 없다(기본 360분이 된다)
  T002  `timeout-minutes` 가 정수가 아니다(표현식·소수) — 값을 읽을 수 없다
  T003  `timeout-minutes` 가 상한을 넘는다
  T004  job 을 읽을 수 없다(여러 줄 흐름 꼴·별칭)

상한은 기본 3분. 태그 빌드(release.yml)는 PR 검사가 아니라 `_LIMITS` 에 파일별로 적는다.
임시 예외: `_EXCEPTIONS` 에 적힌 작업(또는 matrix 칸)만 `EXCEPTION_LIMIT`(4분)까지 허용한다.
matrix 칸은 `timeout-minutes: ${{ matrix.<키> == '<값>' && 4 || 3 }}` 꼴로 쓰고, 칸이 여럿이면
`matrix.db == '14' && 4 || matrix.db == '16' && 4 || 3` 처럼 이어 쓴다. 목록이 비면
`_EXCEPTIONS`·`EXCEPTION_LIMIT`·`_CELL` 과 `check_text` 의 예외 분기를 함께 지운다.
외부 의존성 없이 YAML 의 들여쓰기만 읽는다(`jobs:` 아래 첫 칸이 job, 그 아래 첫 칸이 키).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_LIMIT = 3
# PR 검사가 아닌 워크플로의 파일별 상한(분). 이 표에 없는 파일은 모두 DEFAULT_LIMIT.
_LIMITS = {"release.yml": 15}

# 임시 예외(#161 이 없앤다). (파일, 작업, 칸): 칸은 matrix "키=값", 빈 문자열은 작업 전체.
EXCEPTION_LIMIT = 4
_EXCEPTIONS = frozenset(
    {
        ("pr-check.yml", "postgres", "db=14"),  # #161 — 느린 러너의 한 run 이 3분을 넘겼다(#192)
        ("pr-check.yml", "postgres", "db=16"),  # #161 — 한도에 가까운 run 이 있었다(#227)
        ("pr-check.yml", "postgres", "db=17"),  # #161 — 느린 러너의 한 run 이 3분을 넘겼다(#192)
        ("pr-check.yml", "vendor", ""),  # #161 — 한도에 닿은 run 이 있었다(#227)
    }
)
_ARM = r"matrix\.([A-Za-z0-9_-]+)\s*==\s*'([^']+)'\s*&&\s*(\d+)\s*\|\|\s*"
_CELL = re.compile(r"\$\{\{\s*((?:" + _ARM + r")+)(?P<lo>\d+)\s*\}\}")
_CELL_ARM = re.compile(_ARM)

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


def _allowed(file: str, job: str, key: str, val: str, limit: int) -> int:
    return EXCEPTION_LIMIT if (file, job, f"{key}={val}") in _EXCEPTIONS else limit


def check_text(file: str, text: str) -> list[Violation]:
    limit = _LIMITS.get(file, DEFAULT_LIMIT)
    found: list[Violation] = []
    count = 0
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
        cell = _CELL.fullmatch(value)
        if cell:  # matrix 칸별 값: 적힌 칸만 `hi`, 나머지는 마지막 값 `lo`
            arms = [
                (m.group(1), m.group(2), int(m.group(3))) for m in _CELL_ARM.finditer(cell.group(1))
            ]
            lo = int(cell.group("lo"))
            bad = [
                f"{key}={val}: {_allowed(file, job, key, val, limit)}분"
                for key, val, hi in arms
                if hi > _allowed(file, job, key, val, limit)
            ]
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
            allowed = EXCEPTION_LIMIT if (file, job, "") in _EXCEPTIONS else limit
            if int(value) > allowed:
                found.append(
                    Violation(
                        file, job, "T003", f"timeout-minutes {raw} 가 상한 {allowed}분을 넘는다"
                    )
                )
    if count == 0:  # 한 job 도 못 읽으면 검사가 아무것도 안 본 것이다 — 통과로 치지 않는다
        found.append(Violation(file, "-", "T000", "job 을 하나도 찾지 못했다"))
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
