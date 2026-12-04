"""CI 가 쓰는 판의 고정 — Playwright 판은 한 값, 외부 이미지는 digest."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_playwright_version_is_one_value() -> None:
    """데모 프런트의 `@playwright/test` 가 바뀌면 시험 이미지·글꼴 스크립트의 판도 같이 올린다."""
    web = "django/example/web"
    declared = json.loads(_read(f"{web}/package.json"))["devDependencies"]["@playwright/test"]
    locked = json.loads(_read(f"{web}/package-lock.json"))["packages"]
    image = re.findall(r"playwright:v([\d.]+)-noble", _read("tools/vendor/Dockerfile"))
    fonts = re.findall(r"playwright:v([\d.]+)-noble", _read("tools/pw-fonts.sh"))

    assert locked["node_modules/@playwright/test"]["version"] == declared
    assert image == [declared]
    assert fonts and set(fonts) == {declared}


def test_test_images_are_pinned_by_digest() -> None:
    """DB·Redis·납품 시험 이미지.

    납품되는 `ops/` 의 compose 는 고객이 판을 갱신하므로 대상이 아니다.
    """
    dockerfile = _read("tools/vendor/Dockerfile")
    refs = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    refs += re.findall(r"^COPY --from=(\S+)", dockerfile, re.M)
    workflow = _read(".github/workflows/pr-check.yml")
    redis = re.findall(r"redis:\d[\w.-]*(?:@sha256:[0-9a-f]{64})?", workflow)

    assert refs and redis
    assert [ref for ref in [*refs, *redis] if not DIGEST.search(ref)] == []
    # DB 컨테이너의 이미지는 행렬 칸(tools/ci_gate.py)이 준다.
    assert workflow.count("${{ matrix.image }}") == 2
