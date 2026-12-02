"""워크플로 작업 시간 상한 검사 — 모든 job 에 `timeout-minutes` 가 있고 3분(정수) 이하인가.

    python tools/check_timeouts.py [워크플로 폴더]     (기본 .github/workflows)

PR 검사의 작업 하나는 3분 안에 끝나야 한다(#151). 작업이 3분을 넘으면 GitHub 이 취소해 실패가 된다.
새로 생기는 작업(예: Spring 칸)도 이 검사가 잡는다 — `timeout-minutes` 가 없거나 3 을 넘으면 실패.
재사용 워크플로를 부르는 job(`uses:`)은 `timeout-minutes` 를 둘 수 없어 넘어간다(부른 파일의 몫).

  T001  `timeout-minutes` 가 없다(기본 360분이 된다)
  T002  `timeout-minutes` 가 정수가 아니다(표현식·소수) — 값을 읽을 수 없다
  T003  `timeout-minutes` 가 상한을 넘는다

상한은 기본 3분. 태그 빌드(release.yml)는 PR 검사가 아니라 `_LIMITS` 에 파일별로 적는다.
외부 의존성 없이 YAML 의 job 들여쓰기만 읽는다(`jobs:` 아래 2칸 이름, 4칸 키).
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

_JOB_NAME = re.compile(r"^  ([A-Za-z0-9_-]+):\s*(?:#.*)?$")
_KEY = re.compile(r"^    ([A-Za-z0-9_-]+):\s*(.*?)\s*(?:#.*)?$")


@dataclass(frozen=True)
class Violation:
    file: str
    job: str
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.file}: {self.job}: {self.code} {self.message}"


def _jobs(text: str) -> Iterator[tuple[str, dict[str, str]]]:
    """`jobs:` 아래 job 마다 (이름, 4칸 들여쓴 키→값 한 줄)."""
    in_jobs = False
    name: str | None = None
    keys: dict[str, str] = {}
    for line in text.splitlines():
        if re.match(r"^\S", line):  # 최상위 키
            if name is not None:
                yield name, keys
                name, keys = None, {}
            in_jobs = line.startswith("jobs:")
            continue
        if not in_jobs:
            continue
        job = _JOB_NAME.match(line)
        if job:
            if name is not None:
                yield name, keys
            name, keys = job.group(1), {}
            continue
        key = _KEY.match(line)
        if key and name is not None:
            keys.setdefault(key.group(1), key.group(2))
    if name is not None:
        yield name, keys


def check_text(file: str, text: str) -> list[Violation]:
    limit = _LIMITS.get(file, DEFAULT_LIMIT)
    found: list[Violation] = []
    for job, keys in _jobs(text):
        if "uses" in keys:  # 재사용 워크플로 호출 — 시간 상한은 부른 쪽 파일의 몫
            continue
        raw = keys.get("timeout-minutes")
        if raw is None:
            found.append(Violation(file, job, "T001", f"timeout-minutes 가 없다(상한 {limit}분)"))
        elif not re.fullmatch(r"\d+", raw.strip("\"'")):
            found.append(Violation(file, job, "T002", f"timeout-minutes 를 읽을 수 없다: {raw}"))
        elif int(raw.strip("\"'")) > limit:
            found.append(
                Violation(file, job, "T003", f"timeout-minutes {raw} 가 상한 {limit}분을 넘는다")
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
