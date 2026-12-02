"""Spring 모듈의 시험 실행 수 검사 — 시험이 하나도 안 돈 모듈이 있으면 실패한다.

    python tools/check_spring_tests.py [spring 폴더]     (기본 spring)

`./gradlew build` 뒤에 돈다. Gradle 은 시험 소스가 없으면 `test` 를 `NO-SOURCE` 로 건너뛰고
초록으로 끝나서, 시험이 없는 모듈(또는 시험이 모두 걸러진 모듈)이 통과로 보였다 — 스타터가 그랬다
(HTTP·세션 경계 시험 0건으로 초록).

모듈 목록은 `settings.gradle.kts` 의 `include(...)` 에서 읽고, 각 모듈의
`build/test-results/test/*.xml` 에서 **실행한** 시험 수(건너뜀 제외)를 센다.

  S000  `include(...)` 에서 모듈을 하나도 못 읽었다(읽는 쪽이 틀렸을 수 있다 — 통과로 치지 않는다)
  S001  시험 결과가 없다(`NO-SOURCE` 이거나 시험이 돌지 않았다)
  S002  시험 결과는 있으나 실행한 시험이 0건이다(전부 건너뜀·걸러짐)

시험이 없어도 되는 모듈은 `EXEMPT` 에 까닭과 함께 적는다. 새 모듈은 자동으로 검사 대상이 된다.
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

# 시험을 두지 않는 모듈 — 까닭이 있어야 한다.
EXEMPT: dict[str, str] = {
    "conformance": "`spec/vectors/` 읽기·실행 도우미(시험 전용 모듈, 납품 안 함)",
}


@dataclass(frozen=True)
class Violation:
    module: str
    code: str
    detail: str

    def __str__(self) -> str:
        return f"{self.module}: {self.code} {self.detail}"


def modules(spring: Path) -> list[str]:
    text = (spring / "settings.gradle.kts").read_text(encoding="utf-8")
    block = re.search(r"^include\((.*?)\)", text, re.S | re.M)
    return re.findall(r'"([^"]+)"', block.group(1)) if block else []


def executed(spring: Path, module: str) -> int | None:
    """실행한(건너뜀 제외) 시험 수. 결과 폴더가 없거나 XML 이 하나도 없으면 None."""
    files = sorted((spring / module / "build" / "test-results" / "test").glob("*.xml"))
    if not files:
        return None
    total = 0
    for path in files:
        root = ET.parse(path).getroot()
        total += int(root.get("tests", "0")) - int(root.get("skipped", "0"))
    return total


def check(spring: Path) -> list[Violation]:
    found = modules(spring)
    if not found:
        return [Violation("(settings.gradle.kts)", "S000", "include(...) 에서 모듈을 읽지 못했다")]
    out: list[Violation] = []
    for module in found:
        if module in EXEMPT:
            continue
        count = executed(spring, module)
        if count is None:
            detail = "시험 결과가 없다(NO-SOURCE 이거나 시험이 돌지 않았다)"
            out.append(Violation(module, "S001", detail))
        elif count == 0:
            out.append(Violation(module, "S002", "실행한 시험이 0건이다(전부 건너뜀·걸러짐)"))
    return out


def main(argv: Sequence[str]) -> int:
    spring = Path(argv[0]) if argv else Path("spring")
    violations = check(spring)
    for violation in violations:
        print(violation)
    if violations:
        print(f"시험이 돌지 않은 모듈 {len(violations)}개 — 시험을 두거나 EXEMPT 에 까닭을 적는다")
        return 1
    print(f"모듈 {len(modules(spring))}개 모두 시험을 돌렸다")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
