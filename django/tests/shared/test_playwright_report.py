"""`tools/playwright_report.py` — Playwright JSON 보고서의 프로젝트·spec 별 시간 합(#192)."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "playwright_report", ROOT / "tools" / "playwright_report.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 가 모듈을 찾는다
    spec.loader.exec_module(module)
    return module


report = _load()


def _test(project: str, ms: int) -> dict[str, object]:
    return {"projectName": project, "status": "expected", "results": [{"duration": ms}]}


REPORT = {
    "stats": {"duration": 9000},
    "suites": [
        {
            "file": "bookings.spec.ts",
            "specs": [
                {"title": "a", "file": "bookings.spec.ts", "tests": [_test("t1", 2000)]},
            ],
            "suites": [
                {
                    "title": "묶음",
                    "specs": [
                        {
                            "title": "b",
                            "file": "bookings.spec.ts",
                            "tests": [_test("t1", 1000), _test("t2", 3000)],
                        }
                    ],
                }
            ],
        },
        {
            "file": "visual.spec.ts",
            "specs": [{"title": "v", "tests": [_test("visual-t1", 500)]}],
        },
    ],
}


def test_sums_by_project_and_spec(tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(REPORT), encoding="utf-8")

    rows, total = report.read(path)
    text = report.render(rows, total, top=2)

    assert len(rows) == 4 and total == 9.0
    assert "시험 4건 · 합 6.5초 · 전체 9.0초" in text
    assert "| t1 | 2 | 3.0 |" in text and "| t2 | 1 | 3.0 |" in text
    assert "| visual-t1 | 1 | 0.5 |" in text
    # spec 상위: bookings(6.0초)가 visual(0.5초)보다 앞.
    assert text.index("| bookings.spec.ts | 3 | 6.0 |") < text.index("| visual.spec.ts | 1 | 0.5 |")
