"""core.redirect.safe_next — 벡터 `spec/vectors/core/safe-next.json` 와 소셜 로그인 입구."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sandcorp_kit.core.redirect import safe_next

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads(
    (ROOT / "spec" / "vectors" / "core" / "safe-next.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", VECTORS["cases"], ids=lambda c: c["why"])
def test_vectors(case: dict[str, str]) -> None:
    assert safe_next(case["input"], VECTORS["default"]) == case["output"]


def test_default_is_root_and_non_strings_are_refused() -> None:
    assert safe_next("//evil.example") == "/"
    assert safe_next(None) == "/"
    assert safe_next(b"/x") == "/"
    assert safe_next("//evil.example", "") == ""
