"""`spec/vectors/` 읽기 도우미."""

import json
from pathlib import Path
from typing import Any

import pytest

VECTORS = Path(__file__).resolve().parents[2] / "spec" / "vectors"

# JSON 벡터 파일은 모양을 정적으로 알 수 없다(spec/vectors/README.md 가 정한다).
Vector = dict[str, Any]  # Any: JSON 경계
Case = dict[str, Any]  # Any: JSON 경계


def load(name: str) -> Vector:
    data: Vector = json.loads((VECTORS / name).read_text(encoding="utf-8"))
    return data


def cases(vector: Vector, keys: set[str]) -> list[Any]:  # Any: pytest.param
    """사례 목록. `keys` 밖의 키가 있으면 실행기가 모르는 입력이라 실패한다."""
    names = [case["name"] for case in vector["cases"]]
    assert len(names) == len(set(names)), "사례 이름이 겹친다"
    for case in vector["cases"]:
        unknown = case.keys() - keys - {"name", "expect"}
        assert not unknown, f"{case['name']}: 모르는 키 {sorted(unknown)}"
    return [pytest.param(case, id=case["name"]) for case in vector["cases"]]
