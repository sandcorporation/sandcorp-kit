"""표 규약(`spec/schema/tables.json`) — Django 모델이 낸 표·열·제약의 언어 중립 기록.

Spring 판 이전 파일(Flyway)이 같은 표를 만드는지는 Spring 쪽 계약 시험이 이 파일을 읽어 맞춘다.
모델을 바꾸면 이 시험이 실패한다 — `KIT_UPDATE_SCHEMA=1 uv run pytest tests/test_schema_snapshot.py`
로 파일을 다시 쓰고, 바뀐 표를 Spring 이전 파일에도 반영한다.

열 종류(`type`): `varchar(n)`·`text`·`json`·`int`·`bigint`·`bool`·`datetime`·`ref`(고객 사용자 표를
가리키는 값 — 키트는 그 표를 모르므로 외래키 없이 문자열로 둔다). 유일·색인·외래키는 이름이 아니라
열 묶음으로 적는다. 식이 낀 유일 제약은 `unique_expressions`(이름·열·식 개수)에 따로 적는다.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps
from django.conf import settings
from django.db import models

SNAPSHOT = Path(__file__).resolve().parents[2] / "spec" / "schema" / "tables.json"

_TYPES = {
    "TextField": "text",
    "JSONField": "json",
    "IntegerField": "int",
    "PositiveIntegerField": "int",
    "SmallIntegerField": "int",
    "PositiveSmallIntegerField": "int",
    "AutoField": "int",
    "BigIntegerField": "bigint",
    "PositiveBigIntegerField": "bigint",
    "BigAutoField": "bigint",
    "BooleanField": "bool",
    "DateTimeField": "datetime",
    "BinaryField": "binary",
    "DateField": "date",
    "FloatField": "double",
    "DecimalField": "decimal",
    "UUIDField": "uuid",
    "TimeField": "time",
}


def _kind(field: Any) -> str:  # Any: Django 필드 종류가 많다
    if isinstance(field, models.ForeignKey):
        return _kind(field.target_field)
    internal = field.get_internal_type()
    if internal in {"CharField", "SlugField"}:
        return f"varchar({field.max_length})"
    return _TYPES[internal]


def _column(model: type[models.Model], name: str) -> str:
    field = model._meta.get_field(name)
    assert isinstance(field, models.Field)
    return str(field.column)


def _describe(model: type[models.Model]) -> dict[str, Any]:
    meta = model._meta
    columns: dict[str, Any] = {}
    foreign: list[dict[str, Any]] = []
    for field in meta.concrete_fields:
        entry: dict[str, Any] = {"type": _kind(field), "null": bool(field.null)}
        if isinstance(field, models.ForeignKey):
            target = field.related_model
            assert target is not None and isinstance(target, type)
            if target._meta.label_lower == settings.AUTH_USER_MODEL.lower():
                entry["type"] = "ref"  # 고객 사용자 표 — 외래키 없음
            elif getattr(field, "db_constraint", True):
                foreign.append(
                    {
                        "columns": [str(field.column)],
                        "table": target._meta.db_table,
                        "on": [str(field.target_field.column)],
                    }
                )
        columns[str(field.column)] = entry
    unique = [
        [_column(model, n) for n in c.fields]
        for c in meta.constraints
        if isinstance(c, models.UniqueConstraint) and c.fields
    ]
    unique += [[str(f.column)] for f in meta.concrete_fields if f.unique and not f.primary_key]
    # 식(표현식)이 낀 유일 제약 — 열 묶음만으로는 못 적으니 이름과 「열 + 식 개수」로 적는다.
    # 식은 DB 마다 문법이 달라(H2 는 식 색인이 없다) Spring 판 계약 시험이 PostgreSQL·MySQL 에서
    # 그 색인이 있고 식 자리가 맞는지, 실제 중복 행으로 확인한다.
    expression_unique = [
        {
            "name": c.name,
            "columns": [
                _column(model, e.name)  # type: ignore[attr-defined]  # F 의 name 은 스텁에 없다
                for e in c.expressions
                if isinstance(e, models.F)
            ],
            "expressions": sum(1 for e in c.expressions if not isinstance(e, models.F)),
        }
        for c in meta.constraints
        if isinstance(c, models.UniqueConstraint) and c.contains_expressions
    ]
    indexes = [[_column(model, n) for n in i.fields] for i in meta.indexes]
    pk = [str(f.column) for f in meta.concrete_fields if f.primary_key]
    return {
        "columns": dict(sorted(columns.items())),
        "primary_key": pk,
        "unique": sorted(sorted(u) for u in unique),
        "unique_expressions": sorted(expression_unique, key=lambda e: e["name"]),
        "foreign_keys": sorted(foreign, key=lambda f: f["columns"]),
        "indexes": sorted(sorted(i) for i in indexes),
    }


def snapshot() -> dict[str, Any]:
    tables: dict[str, Any] = {}
    for config in apps.get_app_configs():
        if not config.label.startswith("kit_") or config.label == "kit_testapp":
            continue
        for model in config.get_models():
            if model._meta.managed and not model._meta.proxy:
                tables[model._meta.db_table] = _describe(model)
    return {"tables": dict(sorted(tables.items()))}


def test_schema_snapshot_matches_models() -> None:
    current = snapshot()
    if os.environ.get("KIT_UPDATE_SCHEMA"):
        SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_text(
            json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    recorded = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    if recorded != current:
        pytest.fail("spec/schema/tables.json 이 모델과 다르다 — KIT_UPDATE_SCHEMA=1 로 다시 쓴다")
